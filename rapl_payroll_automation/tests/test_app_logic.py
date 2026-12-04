# Unit tests for the app's own rules, run WITHOUT a bench via tests/frappe_stub.
#
#   python3 -m unittest discover -s rapl_payroll_automation/tests -t .   (from the repo root)
#
# These cover the logic changed in the October 2026 fix round. Anything that
# needs a real database (permission checks, Salary Slip, queries) still has to
# be tested on a site.

import datetime as dt
import os
import sys
import types
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
	sys.path.insert(0, ROOT)

from rapl_payroll_automation.tests.frappe_stub import install, real_frappe_present  # noqa: E402

if real_frappe_present():
	# On a bench: these tests are for running WITHOUT Frappe. Never replace the
	# real framework inside a bench process.
	raise unittest.SkipTest("Stub-based tests; run them outside a bench")

install()

import frappe  # noqa: E402  (the stub)

from rapl_payroll_automation.api import (  # noqa: E402
	payroll_automation_utils as pau,
	attendance_automation,
	attendance_console as ac,
	attendance_data,
	ot_engine,
	processing_common,
	salary_slip_hooks,
)


def ns(**kw):
	return types.SimpleNamespace(**kw)


def settings(**kw):
	base = dict(
		ot_minimum_minutes=45, unpaid_break_minutes=0, ot_hours_divisor=8,
		half_day_leave_type="Auto Half Day", early_exit_cutoff=dt.timedelta(hours=17),
		late_mark_bands=[
			ns(label="L2", from_time=dt.timedelta(hours=10, minutes=1), to_time=dt.timedelta(hours=10, minutes=15), fraction=0.5),
			ns(label="L1", from_time=dt.timedelta(hours=9, minutes=46), to_time=dt.timedelta(hours=10), fraction=0.25),
		],
	)
	base.update(kw)
	s = ns(**base)
	s.get = lambda k, d=None: getattr(s, k, d)
	return s


SHIFT = ns(name="Regular", start_time=dt.timedelta(hours=9, minutes=30), end_time=dt.timedelta(hours=18))


class OvertimeEngine(unittest.TestCase):
	def test_holiday_ot_with_string_date(self):
		# Form / API saves pass attendance_date as a str; holiday_dates holds dates.
		hours = ot_engine.compute_day_ot(
			"2026-10-04 09:00:00", "2026-10-04 17:30:00", 8.5, "2026-10-04", "Present",
			SHIFT, settings(), {dt.date(2026, 10, 4)},
		)
		self.assertAlmostEqual(hours, 8.5)  # whole day, not minutes past 18:00

	def test_unpaid_break_only_on_holidays(self):
		s = settings(unpaid_break_minutes=30)
		hol = ot_engine.compute_day_ot(
			"2026-10-04 09:00:00", "2026-10-04 17:30:00", 8.5, dt.date(2026, 10, 4), "Present",
			SHIFT, s, {dt.date(2026, 10, 4)},
		)
		self.assertAlmostEqual(hol, 8.0)
		reg = ot_engine.compute_day_ot(
			"2026-10-05 09:30:00", "2026-10-05 20:00:00", 0, dt.date(2026, 10, 5), "Present",
			SHIFT, s, set(),
		)
		self.assertAlmostEqual(reg, 2.0)  # measured from shift end, break never enters

	def test_regular_day_whole_minutes(self):
		# 22:43:48 out -> 4:43, the seconds never count.
		h = ot_engine.compute_day_ot("2026-10-05 09:30:00", "2026-10-05 22:43:48", 0,
									 dt.date(2026, 10, 5), "Present", SHIFT, settings(), set())
		self.assertEqual(round(h * 60), 4 * 60 + 43)
		self.assertEqual(h * 60, 283)

	def test_month_total_equals_sum_of_shown_days(self):
		# 20 days, each with leftover seconds: the month must equal the days as
		# shown, not drift up by the hidden seconds (the 51:44 vs 51:39 report).
		total_seconds, shown_minutes = 0, 0
		for i in range(20):
			out = dt.datetime(2026, 9, 1, 20, 30 + (i % 7), 15 + i * 2)   # 20:30:15 .. with seconds
			h = ot_engine.compute_day_ot("2026-09-01 09:30:00", str(out), 0, dt.date(2026, 9, 1),
										 "Present", SHIFT, settings(), set())
			total_seconds += round(h * 3600)
			shown_minutes += (out.replace(second=0) - dt.datetime(2026, 9, 1, 18, 0)).seconds // 60
		self.assertEqual(total_seconds, shown_minutes * 60)

	def test_minimum_overrun_on_shown_minutes(self):
		# 18:45:40 shows 18:45 = 45 minutes, which is NOT more than 45.
		h = ot_engine.compute_day_ot("2026-10-05 09:30:00", "2026-10-05 18:45:40", 0,
									 dt.date(2026, 10, 5), "Present", SHIFT, settings(), set())
		self.assertEqual(h, 0.0)

	def test_minimum_overrun(self):
		at_limit = ot_engine.compute_day_ot(
			"2026-10-05 09:30:00", "2026-10-05 18:45:00", 0, dt.date(2026, 10, 5), "Present",
			SHIFT, settings(), set(),
		)
		self.assertEqual(at_limit, 0.0)

	def test_half_day_earns_ot_past_shift_end_ineligible_nothing(self):
		# RAPL rule from Dec 2026: in late (Half Day) but stays past shift end -> OT too.
		args = ("2026-10-05 10:20:00", "2026-10-05 21:00:00", 0, dt.date(2026, 10, 5))
		self.assertEqual(ot_engine.compute_day_ot(*args, "Half Day", SHIFT, settings(), set()), 3.0)
		self.assertEqual(ot_engine.compute_day_ot(*args, "Absent", SHIFT, settings(), set()), 0.0)
		self.assertEqual(ot_engine.compute_day_ot(*args, "Present", SHIFT, settings(), set(), ot_eligible=False), 0.0)
		# A holiday is pure OT whatever is marked: the whole span (10:20-21:00).
		self.assertAlmostEqual(ot_engine.compute_day_ot(*args, "Half Day", SHIFT, settings(), {dt.date(2026, 10, 5)}), 10 + 40 / 60)

	def test_late_half_day_rule_keeps_ot(self):
		d = AttendanceRules.derive(self, in_time=dt.datetime(2026, 10, 5, 10, 20),
								   out_time=dt.datetime(2026, 10, 5, 20, 0))
		self.assertEqual((d["status"], d["custom_overtime_hours"]), ("Half Day", 2.0))


class AttendanceRules(unittest.TestCase):
	def derive(self, **kw):
		base = dict(
			employee="E1", attendance_date=dt.date(2026, 10, 5),
			in_time=dt.datetime(2026, 10, 5, 9, 30), out_time=dt.datetime(2026, 10, 5, 18, 0),
			working_hours=0, status="Present", leave_type=None, shift="Regular",
			settings=settings(), holiday_dates=set(), ot_eligible=True, flexible_hours=False,
		)
		base.update(kw)
		orig = ot_engine.resolve_shift
		attendance_automation.resolve_shift = lambda name, s: SHIFT
		try:
			return attendance_automation.derive_attendance_fields(**base)
		finally:
			attendance_automation.resolve_shift = orig

	def test_manual_half_day_costs_half_a_day(self):
		d = self.derive(status="Half Day", status_manual=1, half_day_status=None)
		self.assertEqual(d["status"], "Half Day")
		self.assertEqual(d["half_day_status"], "Absent")

	def test_half_day_without_punches_still_costs(self):
		d = self.derive(status="Half Day", in_time=None, out_time=None, status_manual=1)
		self.assertEqual(d["half_day_status"], "Absent")

	def test_half_day_on_holiday_still_costs(self):
		d = self.derive(status="Half Day", holiday_dates={dt.date(2026, 10, 5)}, status_manual=1)
		self.assertEqual(d["half_day_status"], "Absent")

	def test_half_day_from_leave_application_left_to_hrms(self):
		d = self.derive(status="Half Day", leave_type="Casual Leave",
						leave_application="LA-1", half_day_status="Present")
		self.assertEqual(d["half_day_status"], "Present")

	def test_manual_present_left_alone(self):
		d = self.derive(in_time=dt.datetime(2026, 10, 5, 11, 0), status="Present", status_manual=1)
		self.assertEqual(d["status"], "Present")

	def test_late_past_all_bands_is_half_day(self):
		d = self.derive(in_time=dt.datetime(2026, 10, 5, 10, 30))
		self.assertEqual(d["status"], "Half Day")
		self.assertEqual(d["half_day_status"], "Absent")

	def test_band_match_and_early_exit(self):
		d = self.derive(in_time=dt.datetime(2026, 10, 5, 9, 50))
		self.assertEqual(d["custom_late_mark_band"], "L1")
		d = self.derive(out_time=dt.datetime(2026, 10, 5, 16, 30))
		self.assertEqual(d["early_exit"], 1)
		self.assertEqual(d["status"], "Half Day")

	def test_absent_never_carries_a_band(self):
		d = self.derive(in_time=dt.datetime(2026, 10, 5, 9, 50), status="Absent")
		self.assertIsNone(d["custom_late_mark_band"])

	def test_holiday_ot_whole_minutes(self):
		# Holiday span 2h 07m 30s: the 30 seconds are dropped -> 2:07 (2.12 h).
		d = self.derive(in_time=dt.datetime(2026, 10, 4, 9, 0, 0),
						out_time=dt.datetime(2026, 10, 4, 11, 7, 30),
						attendance_date=dt.date(2026, 10, 4), holiday_dates={dt.date(2026, 10, 4)})
		self.assertEqual(d["custom_overtime_hours"], 2.12)

	def test_pinned_ot_survives(self):
		d = self.derive(overtime_manual=1, current_overtime_hours=3.25,
						out_time=dt.datetime(2026, 10, 5, 23, 0))
		self.assertEqual(d["custom_overtime_hours"], 3.25)


class BandOrder(unittest.TestCase):
	def test_bands_sorted_by_time_not_text(self):
		# str(timedelta(9:46)) == "9:46:00" sorts AFTER "10:01:00" as text.
		defs = attendance_data.get_band_definitions(settings())
		self.assertEqual([b["label"] for b in defs], ["L1", "L2"])


class OvertimeTotals(unittest.TestCase):
	"""Hours are added EXACTLY and rounded once -- no per-day rounding bias."""

	def rows(self, minutes_each, days, pinned=None):
		out = []
		for i in range(days):
			exact = minutes_each / 60
			att = {"status": "Present", "overtime_hours": round(exact, 2), "docstatus": 1,
				   "expected_overtime_exact": exact, "overtime_manual": False,
				   "overtime_seconds": round(minutes_each * 60),
				   "late_mark_band": None, "half_day_status": None}
			if pinned and i == 0:
				att.update(overtime_manual=True, overtime_hours=pinned,
						   overtime_seconds=round(pinned * 3600))
			out.append({"date": f"2026-09-{i + 1:02d}", "flags": [], "is_holiday": False,
						"in_service": True, "is_future": False, "attendance": att})
		return out

	def test_47_minutes_for_26_days(self):
		s = attendance_data.summarise(self.rows(47, 26), settings(), dt.date(2026, 10, 5))
		# 26 x 47 min = 1222 min = 20.3667 h. Per-day rounding gave 20.28.
		self.assertEqual(s["overtime_hours"], 20.37)

	def test_drafts_and_leave_day_bands_not_counted(self):
		rows = self.rows(60, 3)
		rows[0]["attendance"]["docstatus"] = 0                      # draft: shown, not paid
		rows[1]["attendance"].update(status="On Leave", late_mark_band="L1")
		rows[2]["attendance"].update(late_mark_band="L1")
		s = attendance_data.summarise(rows, settings(), dt.date(2026, 10, 5))
		self.assertEqual(s["overtime_hours"], 2.0)                   # drafts excluded
		self.assertEqual(s["band_counts"], {"L1": 1})                # leave-day band excluded

	def test_pinned_day_uses_pinned_value(self):
		s = attendance_data.summarise(self.rows(60, 3, pinned=2.5), settings(), dt.date(2026, 10, 5))
		self.assertEqual(s["overtime_hours"], 4.5)


class ConsoleHelpers(unittest.TestCase):
	def test_clean_overrides(self):
		self.assertEqual(ac._clean_overrides(None), {})
		out = ac._clean_overrides({"E1": {"amount": "120", "junk": 5, "ot_rate": ""}})
		self.assertEqual(out, {"E1": {"amount": 120.0}})
		with self.assertRaises(frappe.ValidationError):
			ac._clean_overrides({"E1": {"amount": "abc"}})
		with self.assertRaises(frappe.ValidationError):
			ac._clean_overrides({"E1": {"band_1_count": -1}})
		with self.assertRaises(frappe.ValidationError):
			ac._clean_overrides(["E1"])

	def test_combine(self):
		self.assertEqual(ac._combine("2026-10-05", "9:30"), dt.datetime(2026, 10, 5, 9, 30))
		self.assertIsNone(ac._combine("2026-10-05", ""))
		with self.assertRaises(frappe.ValidationError):
			ac._combine("2026-10-05", "9.30")

	def test_contiguous_blocks(self):
		blocks = ac._contiguous_blocks(["2026-10-07", "2026-10-05", "2026-10-06", "2026-10-09"])
		self.assertEqual([(str(b[0]), str(b[-1])) for b in blocks],
						 [("2026-10-05", "2026-10-07"), ("2026-10-09", "2026-10-09")])

	def test_period_bounds(self):
		self.assertEqual(ac._period_bounds("2026-10-01", "2026-10-31"),
						 (dt.date(2026, 10, 1), dt.date(2026, 10, 31)))
		for bad in (("2026-10-31", "2026-10-01"), ("2026-01-01", "2026-12-31"), (None, "2026-10-31")):
			with self.assertRaises(frappe.ValidationError):
				ac._period_bounds(*bad)

	def test_employee_list(self):
		self.assertIsNone(ac._employee_list(None))
		self.assertEqual(ac._employee_list('["E1","E1","E2"]'), ["E1", "E2"])
		with self.assertRaises(frappe.ValidationError):
			ac._employee_list('{"a":1}')
		with self.assertRaises(frappe.ValidationError):
			ac._employee_list([f"E{i}" for i in range(ac.MAX_EMPLOYEES + 1)])


class Row:
	def __init__(self, idx, **kw):
		self.idx = idx
		self.__dict__.update(kw)
		self.meta = ns(has_field=lambda f: f in ("amount", "ot_hours", "ot_rate"),
					   get_label=lambda f: f)

	def get(self, k, d=None):
		return getattr(self, k, d)


class ProcessingDocs(unittest.TestCase):
	def doc(self, rows, start="2026-10-01", end="2026-10-31"):
		return ns(start_date=start, end_date=end, entries=rows)

	def test_valid(self):
		processing_common.validate_processing_doc(
			self.doc([Row(1, employee="E1", amount=100), Row(2, employee="E2", amount=0)]))

	def test_rejects(self):
		for d in (
			self.doc([], start="2026-10-31", end="2026-10-01"),
			self.doc([Row(1, employee="E1", amount=1), Row(2, employee="E1", amount=2)]),
			self.doc([Row(1, employee="E1", amount=-5)]),
			self.doc([Row(1, employee=None, amount=5)]),
		):
			with self.assertRaises(frappe.ValidationError):
				processing_common.validate_processing_doc(d)

	def test_before_submit(self):
		with self.assertRaises(frappe.ValidationError):
			processing_common.before_submit_processing_doc(self.doc([]))
		with self.assertRaises(frappe.ValidationError):
			processing_common.before_submit_processing_doc(self.doc([Row(1, employee="E1", amount=0)]))
		processing_common.before_submit_processing_doc(self.doc([Row(1, employee="E1", amount=10)]))


class Statutory(unittest.TestCase):
	def test_pt_slabs(self):
		pt = salary_slip_hooks._compute_pt
		self.assertEqual(pt("Male", 8000, 0, 0, 0, "2026-10-01"), 175)
		self.assertEqual(pt("Male", 9000, 2000, 0, 0, "2026-10-01"), 200)
		self.assertEqual(pt("Male", 9000, 2000, 0, 0, "2026-02-01"), 300)
		self.assertEqual(pt("Female", 20000, 0, 0, 0, "2026-10-01"), 0)
		frappe.messages.clear()
		self.assertEqual(pt(None, 50000, 0, 0, 0, "2026-10-01"), 0)
		self.assertTrue(frappe.messages)  # blank gender is reported, not silent

	def test_esi_rounds_up_to_next_rupee(self):
		from rapl_payroll_automation.api.payroll_math import esi_employee_contribution
		doc = ns(deductions=[ns(salary_component="ESI", amount=0)])
		salary_slip_hooks._set_deduction_amount(
			doc, "ESI", esi_employee_contribution(15075), rounding=int)
		self.assertEqual(doc.deductions[0].amount, 114)  # 113.06 -> 114, not 113

	def test_whole_hook_pf_pt_esi(self):
		"""correct_statutory_deductions end to end on a fake slip."""
		class Slip(types.SimpleNamespace):
			def set_net_pay(self):
				self.net_called = True

		slip = Slip(
			employee="E1", start_date="2026-10-01",
			custom_conveyance_for_deductions=0, custom_overtime_for_pt=75,
			earnings=[ns(salary_component="Basic", amount=12000),
					  ns(salary_component="HRA", amount=3000)],
			deductions=[ns(salary_component="PF", amount=0),
						ns(salary_component="Professional Tax", amount=0),
						ns(salary_component="ESI", amount=0)],
		)
		emp = types.SimpleNamespace(gender="Male", custom_pf=1, custom_pt=1, custom_esi=1)
		cfg = settings(pf_salary_component="PF", pt_salary_component="Professional Tax",
					   esi_salary_component="ESI", basic_salary_component=None,
					   hra_salary_component=None)
		orig_db, orig_cfg = frappe.db.get_value, salary_slip_hooks.get_automation_settings
		frappe.db.get_value = lambda *a, **k: emp
		salary_slip_hooks.get_automation_settings = lambda: cfg
		try:
			salary_slip_hooks.correct_statutory_deductions(slip, "validate")
		finally:
			frappe.db.get_value, salary_slip_hooks.get_automation_settings = orig_db, orig_cfg
		amounts = {d.salary_component: d.amount for d in slip.deductions}
		self.assertEqual(amounts["PF"], 1440)                 # 12% of 12,000
		self.assertEqual(amounts["Professional Tax"], 200)    # Male, > 10,000, not Feb
		self.assertEqual(amounts["ESI"], 114)                 # 15,075 x 0.75% = 113.06 -> up
		self.assertTrue(slip.net_called)

	def test_deduction_rounding_is_half_up(self):
		doc = ns(deductions=[ns(salary_component="PF", amount=0)])
		salary_slip_hooks._set_deduction_amount(doc, "PF", 1234.5)
		self.assertEqual(doc.deductions[0].amount, 1235)  # round() would give 1234
		salary_slip_hooks._set_deduction_amount(doc, "PF", 1235.5)
		self.assertEqual(doc.deductions[0].amount, 1236)


if __name__ == "__main__":
	unittest.main()


class HolidayListForPeriod(unittest.TestCase):
	"""The holiday list in force DURING the period -- not the one assigned today."""

	def assignment(self, day):
		# HL-2026 until 31 Dec 2026, HL-2027 from 1 Jan 2027.
		return "HL-2026" if day < dt.date(2027, 1, 1) else "HL-2027"

	def setUp(self):
		self.calls = []
		self.orig = pau.get_holiday_list_for_employee

		def fake(employee, raise_exception=True, as_on=None):
			self.calls.append(as_on)
			return self.assignment(as_on)

		pau.get_holiday_list_for_employee = fake
		hl = sys.modules["hrms.utils.holiday_list"]
		self.had_ranges = hasattr(hl, "get_holiday_list_ranges_for_employee")
		if self.had_ranges:
			self.orig_ranges = hl.get_holiday_list_ranges_for_employee
			del hl.get_holiday_list_ranges_for_employee

	def tearDown(self):
		pau.get_holiday_list_for_employee = self.orig
		if self.had_ranges:
			sys.modules["hrms.utils.holiday_list"].get_holiday_list_ranges_for_employee = self.orig_ranges

	def test_past_month_uses_its_own_list(self):
		# Processing December 2026 -- whatever "today" is.
		r = pau.get_holiday_list_ranges("E1", "2026-12-01", "2026-12-31")
		self.assertEqual(r, [("HL-2026", dt.date(2026, 12, 1), dt.date(2026, 12, 31))])

	def test_change_inside_period_is_split_at_the_right_day(self):
		r = pau.get_holiday_list_ranges("E1", "2026-12-20", "2027-01-10")
		self.assertEqual(r, [("HL-2026", dt.date(2026, 12, 20), dt.date(2026, 12, 31)),
							 ("HL-2027", dt.date(2027, 1, 1), dt.date(2027, 1, 10))])
		self.assertLess(len(self.calls), 10)   # bisection, not one lookup per day

	def test_single_day(self):
		self.assertEqual(pau.get_holiday_list_ranges("E1", "2027-01-05", "2027-01-05"),
						 [("HL-2027", dt.date(2027, 1, 5), dt.date(2027, 1, 5))])

	def test_uses_hrms_ranges_when_available(self):
		hl = sys.modules["hrms.utils.holiday_list"]
		hl.get_holiday_list_ranges_for_employee = lambda e, s, en: [
			{"holiday_list": "HL-A", "from_date": dt.date(2026, 11, 25), "to_date": dt.date(2026, 12, 9)},
			{"holiday_list": "HL-B", "from_date": dt.date(2026, 12, 10), "to_date": dt.date(2027, 2, 1)},
		]
		try:
			r = pau.get_holiday_list_ranges("E1", "2026-12-01", "2026-12-31")
		finally:
			del hl.get_holiday_list_ranges_for_employee
		self.assertEqual(r, [("HL-A", dt.date(2026, 12, 1), dt.date(2026, 12, 9)),
							 ("HL-B", dt.date(2026, 12, 10), dt.date(2026, 12, 31))])
		self.assertEqual(self.calls, [])        # HRMS 16.20+: no fallback lookups


class DisplayText(unittest.TestCase):
	def test_holiday_description_is_plain_text(self):
		frappe.utils.strip_html = lambda t: __import__("re").sub(r"<[^>]*>", "", t)
		raw = '<div class="ql-editor read-mode"><p>Krishna Janmashtami</p></div>'
		self.assertEqual(attendance_data.plain_text(raw), "Krishna Janmashtami")
		self.assertEqual(attendance_data.plain_text("<p>Eid &amp; Diwali</p>"), "Eid & Diwali")
		self.assertIsNone(attendance_data.plain_text(None))


class DraftOverrides(unittest.TestCase):
	"""Console overrides land on the right draft and only there."""

	class Doc(types.SimpleNamespace):
		def save(self):
			self.saved = True

	def late_doc(self):
		row = types.SimpleNamespace(employee="E1", band_1_count=2, band_2_count=0,
									per_day_rate=500.0, amount=250.0)
		return self.Doc(entries=[row])

	def test_ot_amount_never_becomes_late_deduction(self):
		doc = self.late_doc()
		bands = [{"fraction": 0.25}, {"fraction": 0.5}]
		touched = ac._apply_overrides(doc, "late_mark", {"E1": {"amount": 2083.0}}, bands)
		self.assertEqual(touched, [])                 # an OT-only edit is not a late-mark edit
		self.assertEqual(doc.entries[0].amount, 250.0)

	def test_late_override_applies(self):
		doc = self.late_doc()
		bands = [{"fraction": 0.25}, {"fraction": 0.5}]
		ac._apply_overrides(doc, "late_mark", {"E1": {"band_1_count": 4}}, bands)
		self.assertEqual(doc.entries[0].amount, 500)  # 4 x 0.25 x 500, rounded once


class SalaryMonth(unittest.TestCase):
	def test_rates_use_the_month_not_the_period(self):
		self.assertEqual(pau.get_salary_month("2026-10-15"),
						 (dt.date(2026, 10, 1), dt.date(2026, 10, 31), 31))
		self.assertEqual(pau.get_salary_month("2028-02-10")[2], 29)

	def test_processing_period_must_be_one_month(self):
		doc = ns(start_date="2026-10-20", end_date="2026-11-05", entries=[])
		with self.assertRaises(frappe.ValidationError):
			processing_common.validate_processing_doc(doc)
		processing_common.validate_processing_doc(ns(start_date="2026-10-01", end_date="2026-10-15", entries=[]))


class AuditRound3(unittest.TestCase):
	def test_band_gap_seconds_no_longer_free(self):
		# Bands 09:46-10:00 and 10:01-10:15: 10:00:40 used to fall between them.
		band, past = attendance_automation.match_late_band(dt.datetime(2026, 10, 5, 10, 0, 40), settings())
		self.assertEqual((band, past), ("L1", False))
		band, past = attendance_automation.match_late_band(dt.datetime(2026, 10, 5, 10, 15, 30), settings())
		self.assertEqual((band, past), ("L2", False))     # shown as 10:15 -> band, not Half Day
		band, past = attendance_automation.match_late_band(dt.datetime(2026, 10, 5, 10, 16, 0), settings())
		self.assertEqual((band, past), (None, True))

	def test_pin_limits(self):
		bands = [{"label": "L1"}, {"label": "L2"}]
		self.assertIsNone(ac._check_pin("custom_overtime_hours", 2.5, bands))
		self.assertIsNone(ac._check_pin("custom_overtime_hours", "", bands))
		self.assertIsNotNone(ac._check_pin("custom_overtime_hours", -2, bands))
		self.assertIsNotNone(ac._check_pin("custom_overtime_hours", 9999, bands))
		self.assertIsNotNone(ac._check_pin("custom_overtime_hours", "abc", bands))
		self.assertIsNone(ac._check_pin("custom_late_mark_band", "__none__", bands))
		self.assertIsNotNone(ac._check_pin("custom_late_mark_band", "L9", bands))


class AuditRound4(unittest.TestCase):
	def derive(self, **kw):
		return AttendanceRules.derive(self, **kw)

	def test_stale_band_cleared_without_checkin(self):
		d = self.derive(in_time=None, out_time=None, current_late_mark_band="L1")
		self.assertTrue(d.get("reset_band"))
		self.assertIsNone(d["custom_late_mark_band"])

	def test_stale_band_cleared_on_holiday(self):
		d = self.derive(in_time=dt.datetime(2026, 10, 4, 10, 5), attendance_date=dt.date(2026, 10, 4),
						holiday_dates={dt.date(2026, 10, 4)}, current_late_mark_band="L2")
		self.assertTrue(d.get("reset_band"))
		self.assertIsNone(d["custom_late_mark_band"])

	def test_pinned_band_survives_reset(self):
		d = self.derive(in_time=None, late_mark_manual=1, current_late_mark_band="L1")
		self.assertEqual(d["custom_late_mark_band"], "L1")

	def test_partial_advance_recovery_leaves_the_rest(self):
		adv = ns(name="EA1", paid_amount=10000, claimed_amount=0, return_amount=5000)
		# 5,000 recovered and posted: 5,000 still recoverable (it used to be blocked)
		self.assertEqual(ac._recoverable_amount(adv, {"EA1": {"drafts": 0, "scheduled": 5000}}), 5000)
		# 5,000 scheduled but not yet posted: HRMS allows only the other 5,000
		adv0 = ns(name="EA1", paid_amount=10000, claimed_amount=0, return_amount=0)
		self.assertEqual(ac._recoverable_amount(adv0, {"EA1": {"drafts": 0, "scheduled": 5000}}), 5000)
		# a draft recovery exists: nothing offered
		self.assertEqual(ac._recoverable_amount(adv0, {"EA1": {"drafts": 1, "scheduled": 0}}), 0)
		self.assertEqual(ac._recoverable_amount(adv0, {}), 10000)

	def test_advance_hook_saves_after_submit(self):
		from rapl_payroll_automation.api import employee_advance as ea
		calls = []
		doc = types.SimpleNamespace(paid_amount=1000, claimed_amount=200, return_amount=300,
									custom_outstanding_balance=800)
		doc.get = lambda k: getattr(doc, k, None)
		doc.db_set = lambda *a, **k: calls.append(a)
		ea.update_outstanding_balance(doc, "on_update_after_submit")
		self.assertEqual(calls, [("custom_outstanding_balance", 500)])   # written, not just assigned
		ea.update_outstanding_balance(doc, "validate")
		self.assertEqual(doc.custom_outstanding_balance, 500)


class StatutoryRows(unittest.TestCase):
	def test_all_rows_of_a_component_are_summed(self):
		doc = ns(earnings=[ns(salary_component="Conveyance", amount=500),
						   ns(salary_component="Basic", amount=10000),
						   ns(salary_component="Conveyance", amount=300)])
		self.assertEqual(salary_slip_hooks._row_or(doc, "Conveyance", 999), 800)
		self.assertEqual(salary_slip_hooks._row_or(doc, "Overtime", 75), 75)   # no row -> fallback


from rapl_payroll_automation.rapl_payroll_automation.doctype.rapl_late_mark_processing import (  # noqa: E402
	rapl_late_mark_processing as lmp,
)


class WRow(types.SimpleNamespace):
	def get(self, k, d=None):
		return getattr(self, k, d)

	def set(self, k, v):
		setattr(self, k, v)


class LateMarkWaiver(unittest.TestCase):
	LABELS, FRACTIONS = ["L1", "L2"], [0.25, 0.5]

	def setUp(self):
		self._bands = lmp._bands
		lmp._bands = lambda: (self.LABELS, self.FRACTIONS)

	def tearDown(self):
		lmp._bands = self._bands

	def row(self, emp, c1, c2, w1=0, w2=0, reason=None, amount=None, rate=400.0):
		gross = round((c1 * 0.25 + c2 * 0.5) * rate)
		return WRow(idx=1, employee=emp, employee_name=emp, band_1_count=c1, band_2_count=c2,
					band_1_waived=w1, band_2_waived=w2, band_3_waived=0, band_4_waived=0,
					band_5_waived=0, waived_marks=w1 + w2, per_day_rate=rate,
					amount=gross if amount is None else amount, waiver_reason=reason)

	class Doc(types.SimpleNamespace):
		def save(self):
			lmp.apply_waiver_math(self)
			self.saved = True

	def test_validate_prices_from_count_minus_waived(self):
		r = self.row("E1", 4, 4, w2=5, reason="good attendance")
		lmp.apply_waiver_math(ns(entries=[r]))
		self.assertEqual((r.band_2_waived, r.waived_marks), (4, 4))   # capped, not 5
		self.assertEqual((r.amount_before_waiver, r.amount, r.waived_amount), (1200, 400, 800))

	def test_validate_requires_reason(self):
		with self.assertRaises(frappe.ValidationError):
			lmp.apply_waiver_math(ns(entries=[self.row("E1", 2, 0, w1=1)]))

	def test_validate_leaves_unwaived_hand_amount(self):
		r = self.row("E1", 2, 0, amount=999, reason="old")
		lmp.apply_waiver_math(ns(entries=[r]))
		self.assertEqual((r.amount, r.waived_amount, r.waiver_reason), (999, 0, None))

	def test_bulk_waive_all_rows_and_selected(self):
		doc = self.Doc(docstatus=0, entries=[self.row("E1", 4, 4), self.row("E2", 0, 1), self.row("E3", 2, 0)])
		self._doc = lmp._waiver_doc
		lmp._waiver_doc = lambda name: doc
		try:
			p = lmp.preview_waiver("X", mode="band", band=2, marks=5)
			self.assertEqual([r["waived_after"] for r in p["rows"]], [[0, 4], [0, 1], [0, 0]])
			self.assertEqual(p["changed"], 2)
			self.assertFalse(getattr(doc, "saved", False))          # preview never saves
			lmp.apply_waiver("X", mode="band", band=2, marks=5, reason="Diwali")
			e1, e2, e3 = doc.entries
			self.assertEqual((e1.amount, e2.amount, e3.amount), (400, 0, 200))
			self.assertIsNone(e3.waiver_reason)                     # nothing waived there
			# only E3 selected, any band
			lmp.apply_waiver("X", mode="costliest", marks=1, reason="x", employees='["E3"]')
			self.assertEqual((e3.band_1_waived, e3.amount), (1, 100))
			self.assertEqual(e1.band_2_waived, 4)                   # untouched
			lmp.clear_waiver("X", employees=["E1"])
			self.assertEqual((e1.band_2_waived, e1.amount, e1.waived_marks), (0, 1200, 0))
		finally:
			lmp._waiver_doc = self._doc

	def test_apply_needs_reason_and_marks(self):
		doc = self.Doc(docstatus=0, entries=[self.row("E1", 1, 1)])
		self._doc = lmp._waiver_doc
		lmp._waiver_doc = lambda name: doc
		try:
			with self.assertRaises(frappe.ValidationError):
				lmp.apply_waiver("X", mode="costliest", marks=1, reason="  ")
			with self.assertRaises(frappe.ValidationError):
				lmp.preview_waiver("X", mode="costliest", marks=0)
			with self.assertRaises(frappe.ValidationError):
				lmp.preview_waiver("X", mode="band", band=3, marks=1)
		finally:
			lmp._waiver_doc = self._doc

	def test_fully_waived_document_can_submit(self):
		r = self.row("E1", 2, 0, w1=2, reason="r")
		lmp.apply_waiver_math(ns(entries=[r]))
		self.assertEqual(r.amount, 0)
		processing_common.before_submit_processing_doc(ns(entries=[r]))


class LateMarkWaiverEdges(LateMarkWaiver):
	def with_doc(self, rows):
		doc = self.Doc(docstatus=0, entries=rows)
		self._doc = lmp._waiver_doc
		lmp._waiver_doc = lambda name: doc
		self.addCleanup(lambda: setattr(lmp, "_waiver_doc", self._doc))
		return doc

	def test_waiver_never_raises_hand_set_amount(self):
		doc = self.with_doc([self.row("E1", 0, 3, amount=0)])
		p = lmp.preview_waiver("X", mode="costliest", marks=1)
		self.assertEqual((p["rows"][0]["amount_after"], p["rows"][0]["saving"]), (0, 0))
		lmp.apply_waiver("X", mode="costliest", marks=1, reason="r")
		self.assertEqual(doc.entries[0].amount, 0)

	def test_replace_leaves_rows_the_waiver_does_not_reach(self):
		doc = self.with_doc([self.row("E1", 2, 0, w1=1, reason="earlier", amount=100)])
		doc.entries[0].amount_before_waiver = 200
		lmp.apply_waiver("X", mode="band", band=2, marks=1, reason="new")
		r = doc.entries[0]
		self.assertEqual((r.band_1_waived, r.waiver_reason, r.amount), (1, "earlier", 100))

	def test_reapply_refreshes_reason(self):
		doc = self.with_doc([self.row("E1", 2, 0)])
		lmp.apply_waiver("X", mode="band", band=1, marks=1, reason="first")
		lmp.apply_waiver("X", mode="band", band=1, marks=1, reason="second")
		self.assertEqual((doc.entries[0].waiver_reason, doc.entries[0].amount), ("second", 100))

	def test_console_override_on_waived_row_is_pre_waiver_amount(self):
		r = self.row("E1", 0, 3, w2=1, reason="r")
		doc = self.Doc(entries=[r])
		lmp.apply_waiver_math(doc)                      # 600 -> 400
		ac._apply_overrides(doc, "late_mark", {"E1": {"late_amount": 500}},
							[{"fraction": 0.25}, {"fraction": 0.5}])
		self.assertEqual((r.amount_before_waiver, r.amount), (500, 300))


class ProcessingRounding(unittest.TestCase):
	"""validate(): Late Mark rows round DOWN, Overtime rows to nearest."""

	def doc(self, doctype, amount):
		row = Row(1, employee="E1", amount=amount)
		return ns(doctype=doctype, start_date="2026-10-01", end_date="2026-10-31", entries=[row])

	def test_late_mark_down_overtime_nearest(self):
		lm = self.doc("RAPL Late Mark Processing", 646.6)
		processing_common.validate_processing_doc(lm)
		self.assertEqual(lm.entries[0].amount, 646)
		ot = self.doc("RAPL Overtime Processing", 646.6)
		processing_common.validate_processing_doc(ot)
		self.assertEqual(ot.entries[0].amount, 647)


class SlipSetupWarnings(unittest.TestCase):
	def run_it(self, method, rows, ps, late_prorated=0):
		old = getattr(frappe, "get_system_settings", None)
		frappe.get_system_settings = lambda key: method
		old_settings, old_gv = ac.get_automation_settings, frappe.db.get_value
		ac.get_automation_settings = lambda: settings(late_mark_salary_component="Late Mark")
		frappe.db.get_value = lambda *a, **k: late_prorated
		self.addCleanup(lambda: setattr(ac, "get_automation_settings", old_settings))
		self.addCleanup(lambda: setattr(frappe.db, "get_value", old_gv))
		rows = {t: [WRow(**vars(r)) for r in rs] for t, rs in rows.items()}
		try:
			slip = types.SimpleNamespace(
				get=lambda t: rows.get(t, []),
			)
			return ac._slip_setup_warnings(slip, ps)
		finally:
			if old is None:
				del frappe.get_system_settings
			else:
				frappe.get_system_settings = old

	def test_clean_setup_has_no_warnings(self):
		rows = {"earnings": [ns(salary_component="Basic", amount=20730.0)],
				"deductions": [ns(salary_component="Late Mark", amount=647.0)]}
		ps = {"payroll_based_on": "Attendance", "consider_unmarked_attendance_as": "Absent"}
		self.assertEqual(self.run_it("Commercial Rounding", rows, ps), [])

	def test_flags_each_problem(self):
		rows = {"earnings": [ns(salary_component="Basic", amount=20730.16),
							 ns(salary_component="HRA", amount=8884.35)],
				"deductions": []}
		ps = {"payroll_based_on": "Leave"}
		w = self.run_it("Banker's Rounding", rows, ps)
		self.assertEqual(len(w), 4)
		self.assertIn("Commercial Rounding", w[0])
		self.assertIn("Salary Component Basic", w[1])
		self.assertIn("Salary Component HRA", w[2])
		self.assertIn("Attendance", w[3])


class ReviewFixesNov2026(unittest.TestCase):
	def test_negative_late_mark_still_rejected(self):
		row = Row(1, employee="E1", amount=-120)
		doc = ns(doctype="RAPL Late Mark Processing", start_date="2026-10-01",
				 end_date="2026-10-31", entries=[row])
		with self.assertRaises(frappe.ValidationError):
			processing_common.validate_processing_doc(doc)

	def test_fractional_pre_waiver_amount_rounds_down(self):
		from rapl_payroll_automation.api import payroll_math as pm
		# hand-typed 500.6, one 0.5 mark at 400/day waived -> 500 - 200 = 300
		self.assertEqual(pm.waived_row_amount([0, 3], [0, 1], [0.25, 0.5], 400, 500.6), (500, 300))


class SlipSetupWarningsLate(SlipSetupWarnings):
	def test_prorated_late_mark_component_flagged(self):
		ps = {"payroll_based_on": "Attendance", "consider_unmarked_attendance_as": "Absent"}
		w = self.run_it("Commercial Rounding", {"earnings": [], "deductions": []}, ps, late_prorated=1)
		self.assertEqual(len(w), 1)
		self.assertIn("Depends on Payment Days", w[0])

	def test_statistical_and_tax_lines_ignored(self):
		rows = {"earnings": [ns(salary_component="Employer PF", amount=1800.5, do_not_include_in_total=1)],
				"deductions": [ns(salary_component="TDS", amount=10.4, variable_based_on_taxable_salary=1)]}
		ps = {"payroll_based_on": "Attendance", "consider_unmarked_attendance_as": "Absent"}
		self.assertEqual(self.run_it("Commercial Rounding", rows, ps), [])


class OtDivisorPerEmployee(unittest.TestCase):
	def test_employee_value_wins_else_settings(self):
		s = settings(ot_hours_divisor=8)
		self.assertEqual(pau.employee_ot_divisor(settings=s, value=10), 10)
		self.assertEqual(pau.employee_ot_divisor(settings=s, value=0), 8)
		self.assertEqual(pau.employee_ot_divisor(settings=s, value=None), 8)

	def test_driver_rate_nilesh_october(self):
		from rapl_payroll_automation.api import payroll_math as pm
		# 22,000 / 27 days (Floor) / 10 hours = 81.4815; 20:53 of overtime
		r = pm.pay_rates(22000, 31, 4, True, 10)
		self.assertAlmostEqual(r["hourly"], 81.481481, places=5)
		self.assertEqual(pm.ot_amount((20 * 60 + 53) * 60, r["hourly"]), 1702)


class _AD(dict):
	__getattr__ = dict.get


class MonthlySalaryFromBase(unittest.TestCase):
	SSA = [
		{"employee": "E1", "from_date": dt.date(2026, 5, 1), "base": 0},        # old, Monthly-Salary era
		{"employee": "E1", "from_date": dt.date(2026, 10, 1), "base": 30100},
		{"employee": "E1", "from_date": dt.date(2026, 11, 15), "base": 33000},  # mid-month increment
		{"employee": "J1", "from_date": dt.date(2026, 10, 12), "base": 29100},  # joined 12 Oct
	]
	EMP = {"E1": dt.date(2025, 1, 1), "J1": dt.date(2026, 10, 12), "X1": dt.date(2025, 1, 1)}
	FIELD = {"E1": 99999, "J1": 0, "X1": 17000}

	def setUp(self):
		self._ga = frappe.get_all

		def get_all(doctype, filters=None, fields=None, **kw):
			names = filters["employee"][1] if doctype == "Salary Structure Assignment" else filters["name"][1]
			if doctype == "Employee":
				return [_AD(name=n, date_of_joining=self.EMP[n], custom_monthly_salary=self.FIELD[n])
						for n in names]
			return [_AD(a) for a in self.SSA if a["employee"] in names]

		frappe.get_all = get_all
		self.addCleanup(lambda: setattr(frappe, "get_all", self._ga))
		self.s = settings(ot_rate_base_fieldname="custom_monthly_salary")

	def m(self, emp, start):
		return pau.get_monthly_salary(emp, start, self.s)

	def test_month_by_month(self):
		self.assertEqual(self.m("E1", "2026-09-01"), 99999)   # base 0 -> Employee field
		self.assertEqual(self.m("E1", "2026-10-01"), 30100)   # October assignment
		self.assertEqual(self.m("E1", "2026-11-01"), 30100)   # 15 Nov increment: HRMS still uses October's
		self.assertEqual(self.m("E1", "2026-12-01"), 33000)

	def test_joiner_and_legacy(self):
		self.assertEqual(self.m("J1", "2026-10-01"), 29100)   # from the joining date
		self.assertEqual(self.m("X1", "2026-10-01"), 17000)   # no assignment base -> Employee field


class MonthlySalaryMidMonthPeriod(MonthlySalaryFromBase):
	def test_period_not_starting_on_the_first(self):
		# Run for 16-30 Nov: the November slip uses the 1 Oct assignment
		self.assertEqual(self.m("E1", "2026-11-16"), 30100)
		self.assertEqual(self.m("J1", "2026-10-20"), 29100)   # joined 12 Oct, period from 20 Oct


from rapl_payroll_automation.api import salary_sync  # noqa: E402


class EmployeeSalaryFieldsSync(unittest.TestCase):
	def setUp(self):
		self.saved = {}
		self.ssa = {}
		olds = (frappe.get_all, frappe.get_doc, frappe.db.get_value, frappe.db.set_value,
				salary_sync.get_automation_settings, getattr(frappe, "get_meta", None))

		def restore():
			(frappe.get_all, frappe.get_doc, frappe.db.get_value, frappe.db.set_value,
			 salary_sync.get_automation_settings, gm) = olds
			if gm is not None:
				frappe.get_meta = gm
		self.addCleanup(restore)

		frappe.get_all = lambda dt, **kw: [_AD(self.ssa[kw["filters"]["employee"]])] if kw["filters"]["employee"] in self.ssa else []
		frappe.get_doc = lambda dt, name: types.SimpleNamespace(
			_evaluate_all_components=lambda: ({}, {"earnings": self.rows[name]}))
		frappe.db.get_value = lambda *a, **k: {}
		frappe.db.set_value = lambda dt, name, values, **k: self.saved.setdefault(name, {}).update(values)
		frappe.get_meta = lambda dt: types.SimpleNamespace(has_field=lambda f: True)
		salary_sync.get_automation_settings = lambda: settings(basic_salary_component=None, hra_salary_component=None)

	def test_fifty_fifty_and_fixed(self):
		self.ssa = {"59": {"name": "A59", "base": 35530}, "15": {"name": "A15", "base": 36200}}
		self.rows = {
			"A59": [_AD(salary_component="Basic", abbr="B", default_amount=17765),
					_AD(salary_component="House Rent Allowance", abbr="HRA", default_amount=17765)],
			"A15": [_AD(salary_component="Basic", abbr="B", default_amount=25500),
					_AD(salary_component="House Rent Allowance", abbr="HRA", default_amount=10700)],
		}
		salary_sync.sync_employee("59"); salary_sync.sync_employee("15")
		self.assertEqual(self.saved["59"], {"custom_monthly_salary": 35530, "custom_basic": 17765, "custom_hra": 17765})
		self.assertEqual(self.saved["15"], {"custom_monthly_salary": 36200, "custom_basic": 25500, "custom_hra": 10700})

	def test_zero_base_and_no_assignment_left_alone(self):
		self.ssa = {"30": {"name": "OLD", "base": 0}}
		self.rows = {}
		self.assertFalse(salary_sync.sync_employee("30"))
		self.assertFalse(salary_sync.sync_employee("99"))
		self.assertEqual(self.saved, {})

	def test_basic_hra_failure_keeps_monthly(self):
		self.ssa = {"01": {"name": "A01", "base": 54900}}
		frappe.get_doc = lambda dt, name: (_ for _ in ()).throw(RuntimeError("hrms changed"))
		old_log = frappe.log_error
		frappe.log_error = lambda *a, **k: None
		self.addCleanup(lambda: setattr(frappe, "log_error", old_log))
		salary_sync.sync_employee("01")
		self.assertEqual(self.saved["01"], {"custom_monthly_salary": 54900})


class EmployeeStructureAndCTCSync(EmployeeSalaryFieldsSync):
	"""Salary Structure and CTC follow the assignment too."""

	def test_structure_and_stored_ctc(self):
		self.ssa = {"59": {"name": "A59", "base": 35530, "salary_structure": "RAPL 50-50 (Oct 2026)", "ctc": 426360}}
		self.rows = {"A59": [_AD(salary_component="Basic", abbr="B", default_amount=17765),
							 _AD(salary_component="House Rent Allowance", abbr="HRA", default_amount=17765)]}
		salary_sync.sync_employee("59")
		self.assertEqual(self.saved["59"]["custom_salary_structure"], "RAPL 50-50 (Oct 2026)")
		self.assertEqual(self.saved["59"]["ctc"], 426360)

	def test_ctc_computed_when_not_stored(self):
		self.ssa = {"15": {"name": "A15", "base": 36200, "salary_structure": "RAPL Fixed Basic 25500 (Oct 2026)", "ctc": 0}}
		rows = [_AD(salary_component="Basic", abbr="B", default_amount=25500)]

		class Doc(dict):
			__getattr__ = dict.get

			def calculate_ctc_and_gross(self):
				self["ctc"] = 434400

			def _evaluate_all_components(self):
				return {}, {"earnings": rows}
		frappe.get_doc = lambda dt, name: Doc()
		salary_sync.sync_employee("15")
		self.assertEqual(self.saved["15"]["ctc"], 434400)

	def test_unchanged_text_and_number_not_rewritten(self):
		self.ssa = {"59": {"name": "A59", "base": 35530, "salary_structure": "S1", "ctc": 426360}}
		self.rows = {"A59": [_AD(salary_component="Basic", abbr="B", default_amount=17765)]}
		frappe.db.get_value = lambda *a, **k: {"custom_monthly_salary": 35530.0, "custom_basic": 17765.0,
											   "custom_salary_structure": "S1", "ctc": 426360.0}
		self.assertFalse(salary_sync.sync_employee("59"))
		frappe.db.get_value = lambda *a, **k: {"custom_monthly_salary": 35530.0, "custom_basic": 17765.0,
											   "custom_salary_structure": "OLD", "ctc": 426360.0}
		self.assertTrue(salary_sync.sync_employee("59"))
		self.assertEqual(self.saved["59"], {"custom_salary_structure": "S1"})


from rapl_payroll_automation.api import payroll_entry_naming as pen  # noqa: E402


class PayrollEntryNaming(unittest.TestCase):
	def setUp(self):
		self.taken = set()
		self.counter = {}
		old = (pen._next_name, frappe.db.exists)
		self.addCleanup(lambda: (setattr(pen, "_next_name", old[0]), setattr(frappe.db, "exists", old[1])))

		def nxt(prefix):
			self.counter[prefix] = self.counter.get(prefix, 0) + 1
			return f"{prefix}{self.counter[prefix]}"
		pen._next_name = nxt
		frappe.db.exists = lambda dt, name: name in self.taken

	def name(self, **kw):
		doc = _AD(company="RAPL", **kw)
		pen.autoname(doc)
		return doc.__dict__.get("name")   # set as an attribute, like a Document

	def test_month_of_start_date_not_creation(self):
		self.assertEqual(self.name(start_date="2026-10-01", posting_date="2026-10-31"), "PE-10/2026-2027-1")
		self.assertEqual(self.name(start_date="2026-10-01"), "PE-10/2026-2027-2")

	def test_january_to_march_belong_to_previous_fiscal_year(self):
		self.assertEqual(self.name(start_date="2027-02-01"), "PE-02/2026-2027-1")
		self.assertEqual(self.name(start_date="2027-04-01"), "PE-04/2027-2028-1")

	def test_skips_names_already_taken(self):
		self.taken = {"PE-09/2026-2027-1"}   # e.g. made by a rename, series never moved
		self.assertEqual(self.name(start_date="2026-09-01"), "PE-09/2026-2027-2")

	def test_amendment_left_to_frappe(self):
		self.assertIsNone(self.name(start_date="2026-10-01", amended_from="PE-10/2026-2027-1"))

	def test_posting_date_when_no_start_date(self):
		self.assertEqual(self.name(posting_date="2026-08-31"), "PE-08/2026-2027-1")


from rapl_payroll_automation.api import pay_acknowledgement as pack  # noqa: E402


class PayAcknowledgementRegister(unittest.TestCase):
	"""What the register prints, what counts as a correction, and when a
	Salary Slip may be submitted."""

	def test_hhmm(self):
		self.assertEqual(pack.hhmm(4.5), "4:30")
		self.assertEqual(pack.hhmm(0), "0:00")
		self.assertEqual(pack.hhmm(12.2583), "12:15")   # 12 h 15.5 min rounds to the minute
		self.assertEqual(pack.hhmm(None), "0:00")

	def test_late_detail_follows_band_order(self):
		self.assertEqual(pack.late_detail({"1/4": 2, "1/6": 1}, ["1/6", "1/4"]), (3, "1x1/6, 2x1/4"))
		self.assertEqual(pack.late_detail({"1/4": 0}, ["1/6", "1/4"]), (0, ""))
		self.assertEqual(pack.late_detail({}, None), (0, ""))

	def test_attendance_figures(self):
		f = pack.attendance_figures({"present": 24, "half_day": 2, "absent": 1, "no_record": 1,
									 "band_counts": {"1/4": 2}, "overtime_hours": 4.5}, ["1/6", "1/4"])
		self.assertEqual(f["present"], 25.0)   # half days count half
		self.assertEqual(f["absent"], 3.0)     # absent + no record + unpaid halves
		self.assertEqual((f["late_marks"], f["late_detail"]), (2, "2x1/4"))
		self.assertEqual(f["ot_hours"], 4.5)

	def test_correction_text(self):
		printed = {"present": 25, "absent": 3, "late_marks": 2, "late_detail": "2x1/4", "ot_hours": 2.5}
		self.assertEqual(pack.correction_text(printed, dict(printed)), "")
		now = dict(printed, ot_hours=4.5, absent=2, present=26)
		self.assertEqual(pack.correction_text(printed, now), "Present 25 -> 26; Absent 3 -> 2; OT 2:30 -> 4:30")
		self.assertIn("LM 2 (2x1/4) -> 1 (1x1/4)",
					  pack.correction_text(printed, dict(printed, late_marks=1, late_detail="1x1/4")))
		# A few seconds of OT that do not change the printed minute are not a correction.
		self.assertEqual(pack.correction_text(printed, dict(printed, ot_hours=2.5001)), "")

	def row(self, **kw):
		r = {"employee": "41", "printed_present": 24.5, "printed_absent": 6.5, "printed_late_marks": 0,
			 "printed_late_detail": "", "printed_ot_hours": 2.5}
		r.update(kw)
		return r

	def test_register_hash(self):
		a = pack.register_hash([self.row(), self.row(employee="92")])
		self.assertEqual(a, pack.register_hash([self.row(employee="92"), self.row()]))   # order-free
		self.assertNotEqual(a, pack.register_hash([self.row(printed_ot_hours=3), self.row(employee="92")]))
		self.assertEqual(pack.verification_code("a1b2c3d4e5"), "A1B2-C3D4")

	def test_slip_problem(self):
		signed = {"status": "Signed", "signed_net_pay": 23588}
		self.assertIsNone(pack.slip_problem(signed, 1, 23588.0))
		self.assertIn("signed for 23588.00", pack.slip_problem(signed, 1, 23876))
		self.assertIn("not submitted", pack.slip_problem(signed, 0, 23588))
		self.assertIn("no Pay Acknowledgement Register", pack.slip_problem(None, None, 1))
		self.assertIn("not on", pack.slip_problem(None, 1, 1))
		self.assertIn("Disputed", pack.slip_problem({"status": "Disputed"}, 1, 1))
		self.assertIn("Pending", pack.slip_problem({"status": "Pending"}, 1, 1))
		self.assertIsNone(pack.slip_problem({"status": "Exempt"}, 1, 999))

	def test_batch_error_is_not_a_validation_error(self):
		# HRMS skips a slip that raises ValidationError and submits the rest,
		# leaving the skipped ones without an accrual Journal Entry later.
		self.assertFalse(issubclass(pack.PayAcknowledgementMissing, frappe.ValidationError))


class PayAcknowledgementBandColumns(unittest.TestCase):
	def test_columns_follow_band_order(self):
		self.assertEqual(pack.band_columns(["1/6", "1/4", "1/2"], {"1/4": 2, "1/6": 1}), [1, 2, 0, 0, 0])

	def test_band_beyond_last_column_is_not_dropped(self):
		labels = ["a", "b", "c", "d", "e"]
		self.assertEqual(pack.band_columns(labels, {"e": 1, "f": 2}), [0, 0, 0, 0, 3])

	def test_no_bands(self):
		self.assertEqual(pack.band_columns([], {}), [0, 0, 0, 0, 0])


from rapl_payroll_automation.api import pay_statement as pst  # noqa: E402


class PayStatementDays(unittest.TestCase):
	def row(self, **kw):
		r = {"date": "2026-11-02", "day_label": "Mon", "in_service": True, "is_holiday": False,
			 "is_weekly_off": False, "is_future": False, "attendance": None}
		r.update(kw)
		return r

	def test_codes(self):
		att = {"docstatus": 1, "status": "Half Day", "in_time": "2026-11-02 10:40:00", "out_time": None,
			   "working_hours": 4.25, "overtime_hours": 0, "late_mark_band": None}
		self.assertEqual(pst.day_line(self.row(attendance=att))["code"], "HD")
		self.assertEqual(pst.day_line(self.row(attendance=att))["hours"], "4:15")
		self.assertEqual(pst.day_line(self.row(is_holiday=True, is_weekly_off=True))["code"], "WO")
		self.assertEqual(pst.day_line(self.row())["code"], "NR")
		self.assertEqual(pst.day_line(self.row(in_service=False))["note"], "Not in service")

	def test_ot_and_late(self):
		att = {"docstatus": 1, "status": "Present", "in_time": "2026-11-02 10:05:00",
			   "out_time": "2026-11-02 20:00:00", "working_hours": 9.9, "overtime_hours": 1.5,
			   "late_mark_band": "1/4"}
		line = pst.day_line(self.row(attendance=att))
		self.assertEqual((line["in"], line["out"], line["ot"], line["late"]), ("10:05", "20:00", "1:30", "1/4"))


from unittest import mock  # noqa: E402

from rapl_payroll_automation.api import console_deductions as cded  # noqa: E402


class _Doc(types.SimpleNamespace):
	def set(self, k, v):
		setattr(self, k, v)

	def insert(self):
		self.inserted = True
		self.name = "HR-ADS-TEST"

	def submit(self):
		self.submitted = True


class ConsoleDeductions(unittest.TestCase):
	"""+ Deduction from the Attendance Console: guards and the Additional Salary it makes."""

	def setUp(self):
		self.made = []
		emp = types.SimpleNamespace(name="41", company="Rinix Automation Pvt Ltd",
									date_of_joining="2025-01-10", relieving_date=None)
		emp.get = lambda k, d=None: getattr(emp, k, d)
		self.emp = emp
		meta = types.SimpleNamespace(has_field=lambda f: True)
		patches = [
			mock.patch.object(cded, "_require_hr", lambda: None),
			mock.patch.object(cded, "_employee", lambda e: self.emp),
			mock.patch.object(cded, "get_deduction_components",
							  lambda: [types.SimpleNamespace(name="Penalty")]),
			mock.patch.object(cded, "_block_reason", lambda *a: None),
			mock.patch.object(cded, "_slip", lambda *a: []),
			mock.patch.object(cded.frappe, "get_meta", lambda dt: meta, create=True),
			mock.patch.object(cded.frappe, "new_doc", self.new_doc),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def new_doc(self, doctype):
		d = _Doc(doctype=doctype)
		self.made.append(d)
		return d

	def add(self, **kw):
		args = dict(employee="41", start_date="2026-12-01", end_date="2026-12-31",
					salary_component="Penalty", amount=500, reason="Late to shift on 12 Dec")
		args.update(kw)
		return cded.add_deduction(**args)

	def test_creates_submitted_one_off_additional_salary(self):
		self.add()
		d = self.made[0]
		self.assertEqual((d.doctype, d.employee, d.salary_component, d.amount), ("Additional Salary", "41", "Penalty", 500))
		self.assertEqual(str(d.payroll_date), "2026-12-01")
		self.assertEqual((d.overwrite_salary_structure_amount, d.is_recurring), (0, 0))
		self.assertEqual(d.custom_reason, "Late to shift on 12 Dec")
		self.assertTrue(d.inserted and d.submitted)

	def test_dated_from_joining_when_joined_mid_month(self):
		self.emp.date_of_joining = "2026-12-15"
		self.add()
		self.assertEqual(str(self.made[0].payroll_date), "2026-12-15")

	def test_refuses_bad_input(self):
		with self.assertRaises(frappe.ValidationError):
			self.add(amount=0)
		with self.assertRaises(frappe.ValidationError):
			self.add(reason="  no ")
		with self.assertRaises(frappe.ValidationError):
			self.add(salary_component="Provident Fund")
		with self.assertRaises(frappe.ValidationError):
			self.add(start_date="2026-12-05")   # not a whole month
		self.assertEqual(self.made, [])

	def test_refuses_when_locked(self):
		with mock.patch.object(cded, "_block_reason", lambda *a: "41 has already signed for December 2026."):
			with self.assertRaises(frappe.ValidationError) as cm:
				self.add()
		self.assertIn("already signed", str(cm.exception))
		self.assertEqual(self.made, [])

	def test_refuses_after_relieving(self):
		self.emp.relieving_date = "2026-11-28"
		with self.assertRaises(frappe.ValidationError):
			self.add()

	def test_reports_draft_slip(self):
		with mock.patch.object(cded, "_slip", lambda *a: [types.SimpleNamespace(name="SS-1", docstatus=0)]):
			self.assertEqual(self.add()["draft_slip"], "SS-1")


from rapl_payroll_automation.api import attendance_console as acon  # noqa: E402


class PunchesMakePresent(unittest.TestCase):
	"""Typing check-in and check-out onto an Absent day makes it Present."""

	def test_both_punches_on_absent(self):
		self.assertTrue(acon.punches_make_present("Absent", "09:30", "18:30", {"in_time": "09:30", "out_time": "18:30"}, 0))
		self.assertTrue(acon.punches_make_present("Absent", "09:30", "18:30", {"out_time": "18:30"}, 0))

	def test_not_with_one_punch(self):
		self.assertFalse(acon.punches_make_present("Absent", "09:30", None, {"in_time": "09:30"}, 0))

	def test_not_when_status_chosen_or_pinned(self):
		self.assertFalse(acon.punches_make_present("Absent", "09:30", "18:30", {"in_time": "09:30", "status": "Absent"}, 0))
		self.assertFalse(acon.punches_make_present("Absent", "09:30", "18:30", {"in_time": "09:30"}, 1))

	def test_not_when_punches_untouched_or_not_absent(self):
		self.assertFalse(acon.punches_make_present("Absent", "09:30", "18:30", {"custom_attendance_type": "Site Visit"}, 0))
		self.assertFalse(acon.punches_make_present("Half Day", "09:30", "18:30", {"in_time": "09:30"}, 0))
		self.assertFalse(acon.punches_make_present("On Leave", "09:30", "18:30", {"in_time": "09:30"}, 0))


class HolidayOtWithoutPunches(unittest.TestCase):
	"""A weekly off / holiday marked Present with no punches earns the standard
	hours from Settings; anything less than that earns nothing."""

	SUN = dt.date(2026, 12, 6)
	derive = AttendanceRules.derive

	def ot(self, in_time=None, out_time=None, status="Present", hol=True, **s):
		return ot_engine.compute_day_ot(in_time, out_time, 0, self.SUN, status, SHIFT,
										settings(**{"holiday_ot_hours_without_punches": 8, **s}),
										{self.SUN} if hol else set())

	def test_engine(self):
		self.assertEqual(self.ot(), 8.0)
		self.assertEqual(self.ot(holiday_ot_hours_without_punches=6.5), 6.5)
		self.assertEqual(self.ot(hol=False), 0.0)              # a normal day: no OT without punches
		self.assertEqual(self.ot(status="Half Day"), 0.0)
		self.assertEqual(self.ot(status="Absent"), 0.0)
		self.assertEqual(self.ot(in_time="2026-12-06 09:30:00"), 0.0)   # one punch: still missing
		# With punches the real span still counts, not the standard hours.
		self.assertEqual(self.ot("2026-12-06 09:30:00", "2026-12-06 13:30:00"), 4.0)

	def test_engine_ineligible_or_unset(self):
		self.assertEqual(ot_engine.compute_day_ot(None, None, 0, self.SUN, "Present", SHIFT,
												  settings(holiday_ot_hours_without_punches=8), {self.SUN},
												  ot_eligible=False), 0.0)
		self.assertEqual(ot_engine.compute_day_ot(None, None, 0, self.SUN, "Present", SHIFT,
												  settings(), {self.SUN}), 0.0)   # setting absent

	def test_attendance_field(self):
		d = self.derive(attendance_date=self.SUN, in_time=None, out_time=None,
						holiday_dates={self.SUN}, settings=settings(holiday_ot_hours_without_punches=8))
		self.assertEqual((d["custom_overtime_hours"], d["custom_overtime"]), (8.0, 1))
		d = self.derive(attendance_date=self.SUN, in_time=None, out_time=None, holiday_dates=set(),
						settings=settings(holiday_ot_hours_without_punches=8))
		self.assertEqual(d["custom_overtime_hours"], 0)

	def test_hand_set_ot_wins(self):
		d = self.derive(attendance_date=self.SUN, in_time=None, out_time=None, holiday_dates={self.SUN},
						settings=settings(holiday_ot_hours_without_punches=8),
						overtime_manual=1, current_overtime_hours=5)
		self.assertEqual(d["custom_overtime_hours"], 5.0)


class ShiftOtMinimum(unittest.TestCase):
	"""A shift can set its own 'OT starts after' minutes (09:30-20:00, 10 min)."""

	LONG = ns(name="Long", start_time=dt.timedelta(hours=9, minutes=30), end_time=dt.timedelta(hours=20),
			  custom_ot_minimum_minutes=10)

	def ot(self, out, shift):
		return ot_engine.compute_day_ot("2026-12-07 09:30:00", out, 0, dt.date(2026, 12, 7), "Present",
										shift, settings(), set())

	def test_shift_minimum(self):
		self.assertEqual(self.ot("2026-12-07 20:10:00", self.LONG), 0.0)                 # not past 10 min
		self.assertAlmostEqual(self.ot("2026-12-07 20:12:00", self.LONG), 12 / 60)       # counted from 20:00
		self.assertAlmostEqual(self.ot("2026-12-07 21:00:00", self.LONG), 1.0)

	def test_blank_uses_settings(self):
		blank = ns(name="L0", start_time=self.LONG.start_time, end_time=self.LONG.end_time, custom_ot_minimum_minutes=0)
		self.assertEqual(self.ot("2026-12-07 20:30:00", blank), 0.0)                    # 45 from Settings
		self.assertEqual(self.ot("2026-12-07 20:30:00", SHIFT), self.ot("2026-12-07 20:30:00", SHIFT))
		self.assertEqual(ot_engine.ot_minimum_minutes(SHIFT, settings()), 45)          # no field at all


class FlexibleHours(unittest.TestCase):
	"""Employee > Flexible hours: no late mark, no automatic half day / early exit."""

	derive = AttendanceRules.derive

	def test_late_arrival_is_not_banded_or_halved(self):
		d = self.derive(in_time=dt.datetime(2026, 10, 5, 11, 0), flexible_hours=True)
		self.assertEqual((d["status"], d["custom_late_mark_band"], d["early_exit"]), ("Present", None, 0))
		normal = self.derive(in_time=dt.datetime(2026, 10, 5, 11, 0), flexible_hours=False)
		self.assertEqual(normal["status"], "Half Day")          # the same punch for anyone else

	def test_early_exit_is_not_halved(self):
		d = self.derive(out_time=dt.datetime(2026, 10, 5, 15, 0), flexible_hours=True)
		self.assertEqual((d["status"], d["early_exit"]), ("Present", 0))

	def test_manual_half_day_still_costs(self):
		d = self.derive(status="Half Day", status_manual=1, flexible_hours=True)
		self.assertEqual((d["status"], d["half_day_status"]), ("Half Day", "Absent"))

	def test_ot_follows_ot_tick(self):
		late_out = dict(out_time=dt.datetime(2026, 10, 5, 20, 0), flexible_hours=True)
		self.assertEqual(self.derive(ot_eligible=False, **late_out)["custom_overtime_hours"], 0.0)
		self.assertEqual(self.derive(ot_eligible=True, **late_out)["custom_overtime_hours"], 2.0)


class ConsoleOtRule(unittest.TestCase):
	"""The 'OT after 20:10 · ÷10' line under a name: only what differs from the default."""

	def label(self, divisor=8, end="18:00", after="18:45", ot=True):
		return acon.ot_rule_label(divisor, 8, end, after, "18:00", "18:45", ot)

	def test_default_shows_nothing(self):
		self.assertEqual(self.label(), "")

	def test_long_shift_employee(self):
		self.assertEqual(self.label(divisor=10, end="20:00", after="20:10"), "OT after 20:10 · ÷10")

	def test_driver_manual_ot_shows_only_divisor(self):
		self.assertEqual(self.label(divisor=10, ot=False), "÷10")

	def test_time_helpers(self):
		self.assertEqual(acon._minutes_of(dt.timedelta(hours=20)), 1200)
		self.assertEqual(acon._minutes_of("9:30:00"), 570)
		self.assertEqual(acon._clock(1200 + 10), "20:10")
		self.assertEqual(acon._clock(23 * 60 + 50 + 20), "00:10")


from rapl_payroll_automation.api import statutory_ticks as stt  # noqa: E402
from rapl_payroll_automation.api import payroll_payments as ppay  # noqa: E402


class AssignmentTicks(unittest.TestCase):
	"""PF / ESI / PT from the Salary Structure Assignment when the structure reads them there."""

	CONDITIONS = {
		"RAPL 50-50": ["custom_pf_applicable", "custom_esi_applicable", "custom_pt_applicable", None],
		"Old 50-50": ["custom_pf == 1", "custom_esi == 1", "custom_pt == 1"],
	}

	def setUp(self):
		frappe.local.__dict__.pop("rapl_structure_reads", None)
		emp = {"custom_pf": 0, "custom_esi": 0, "custom_pt": 1}
		patches = [
			mock.patch.object(stt.frappe, "get_all", lambda dt, filters=None, pluck=None, **k:
							  self.CONDITIONS.get(filters["parent"], []), create=True),
			mock.patch.object(stt.frappe.db, "get_value", lambda *a, **k: dict(emp), create=True),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def test_new_structure_reads_assignment(self):
		ssa = {"custom_pf_applicable": 1, "custom_esi_applicable": 1, "custom_pt_applicable": 0}
		self.assertEqual(stt.slip_ticks("29", "RAPL 50-50", ssa), {"pf": True, "esi": True, "pt": False})
		self.assertTrue(stt.reads_all_ticks("RAPL 50-50"))

	def test_old_structure_reads_employee(self):
		ssa = {"custom_pf_applicable": 1, "custom_esi_applicable": 1, "custom_pt_applicable": 0}
		self.assertEqual(stt.slip_ticks("29", "Old 50-50", ssa), {"pf": False, "esi": False, "pt": True})
		self.assertFalse(stt.reads_all_ticks("Old 50-50"))

	def test_no_assignment_falls_back(self):
		self.assertEqual(stt.slip_ticks("29", "RAPL 50-50", None), {"pf": False, "esi": False, "pt": True})


class EarlyExitPerShift(unittest.TestCase):
	def test_shift_cutoff_wins(self):
		s = settings()
		long = ns(custom_early_exit_before="18:30:00")
		day = dt.date(2026, 12, 7)
		self.assertTrue(attendance_automation.is_early_exit("2026-12-07 18:00:00", day, s, long))
		self.assertFalse(attendance_automation.is_early_exit("2026-12-07 18:00:00", day, s, None))   # 17:00 default
		self.assertFalse(attendance_automation.is_early_exit("2026-12-07 18:45:00", day, s, long))

	def test_blank_shift_uses_settings(self):
		s = settings()
		blank = ns(custom_early_exit_before=None)
		self.assertTrue(attendance_automation.is_early_exit("2026-12-07 16:30:00", dt.date(2026, 12, 7), s, blank))


class PaymentEntriesPlan(unittest.TestCase):
	"""Bank vs Cash by Salary Mode; already-paid and nothing-to-pay left out."""

	def setUp(self):
		rows = [
			ns(name="SS-1", employee="01", salary_structure="S", salary_component="Basic", amount=20000, parentfield="earnings"),
			ns(name="SS-1", employee="01", salary_structure="S", salary_component="PF", amount=1800, parentfield="deductions"),
			ns(name="SS-2", employee="60", salary_structure="S", salary_component="Basic", amount=23000, parentfield="earnings"),
			ns(name="SS-3", employee="70", salary_structure="S", salary_component="Basic", amount=15000, parentfield="earnings"),
			ns(name="SS-4", employee="80", salary_structure="S", salary_component="Basic", amount=0, parentfield="earnings"),
		]
		for r in rows:
			r.get = (lambda rr: (lambda k, d=None: getattr(rr, k, d)))(r)
		self.pe = ns(name="PE-12/2026-2027-1", company="Rinix Automation Pvt Ltd", payment_account="HDFC - RAPL",
					 get_salary_slip_details=lambda withheld: rows)
		self.pe.get = lambda k, d=None: getattr(self.pe, k, d)
		modes = [("01", "Bank"), ("60", "Cash"), ("70", None), ("80", "Bank")]
		names = [("01", "A"), ("60", "B"), ("70", "C"), ("80", "D")]
		calls = {"n": 0}

		def get_all(dt, filters=None, fields=None, as_list=False, **k):
			calls["n"] += 1
			return modes if "salary_mode" in (fields or []) else names

		patches = [
			mock.patch.object(ppay, "_employee_wise", lambda: True),
			mock.patch.object(ppay, "_already_paid", lambda pe: ({"70"}, ["JE-1"])),
			mock.patch.object(ppay.frappe, "get_all", get_all, create=True),
			mock.patch.object(ppay.frappe.db, "get_value", lambda *a, **k: 0, create=True),
			mock.patch.object(ppay.frappe, "get_cached_value", lambda *a, **k: "Cash - RAPL", create=True),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def test_groups(self):
		p = ppay.plan(self.pe)
		by = {g["mode"]: g for g in p["groups"]}
		self.assertEqual(list(by["Bank"]["employees"]), ["01"])
		self.assertEqual(by["Bank"]["total"], 18200)
		self.assertEqual(by["Bank"]["account"], "HDFC - RAPL")
		self.assertEqual(list(by["Cash"]["employees"]), ["60"])
		self.assertEqual(by["Cash"]["account"], "Cash - RAPL")
		self.assertEqual(len(p["skipped"]), 2)   # 70 already paid, 80 nothing to pay


class StatementDayOt(unittest.TestCase):
	"""The printed statement shows the Console's OT, not the stale stored figure."""

	def test_uses_worked_out_ot(self):
		from rapl_payroll_automation.api import pay_statement
		self.assertEqual(pay_statement.day_ot_hours({"overtime_seconds": 0, "overtime_hours": 2.0}), 0)
		self.assertEqual(pay_statement.day_ot_hours({"overtime_seconds": 1800, "overtime_hours": 2.0}), 0.5)
		self.assertEqual(pay_statement.day_ot_hours({"overtime_hours": 1.25}), 1.25)


from rapl_payroll_automation.api import auto_recalc  # noqa: E402


class AutoRecalc(unittest.TestCase):
	"""Stored attendance kept current: which records, which shift, when to queue."""

	def test_shift_for_latest_active_assignment(self):
		rows = [ns(shift_type="Regular 10h", end_date=None), ns(shift_type="Regular", end_date=None)]
		with mock.patch.object(auto_recalc.frappe, "get_all", lambda *a, **k: rows, create=True):
			self.assertEqual(auto_recalc.shift_for("29", "2026-11-05"), "Regular 10h")

	def test_shift_for_skips_ended_and_falls_back(self):
		rows = [ns(shift_type="Regular", end_date="2026-10-31")]
		with mock.patch.object(auto_recalc.frappe, "get_all", lambda *a, **k: rows, create=True):
			self.assertEqual(auto_recalc.shift_for("29", "2026-11-05", "Default"), "Default")

	def test_records_by_shift_includes_blank_for_reference(self):
		rows = [ns(name="A", shift="Regular"), ns(name="B", shift=None), ns(name="C", shift="Regular 10h")]
		with mock.patch.object(auto_recalc.frappe, "get_all", lambda *a, **k: list(rows), create=True), \
				mock.patch.object(auto_recalc.frappe.db, "get_single_value", lambda *a: "Regular", create=True):
			self.assertEqual([r.name for r in auto_recalc.records(shifts=["Regular"])], ["A", "B"])
			self.assertEqual([r.name for r in auto_recalc.records(shifts=["Regular 10h"])], ["C"])

	def test_changed(self):
		meta = ns(has_field=lambda f: True)
		before = {"end_time": "20:00:00"}
		doc = ns(meta=meta, get_doc_before_save=lambda: ns(get=lambda f: before.get(f)))
		doc.get = lambda f: {"end_time": "19:30:00"}.get(f)
		self.assertTrue(auto_recalc._changed(doc, ("end_time",)))
		doc.get = lambda f: {"end_time": "20:00:00"}.get(f)
		self.assertFalse(auto_recalc._changed(doc, ("end_time",)))


class RecalculateInBatches(unittest.TestCase):
	def test_batches_and_merges(self):
		calls = []

		def fake_apply(changes, confirm_processed=0):
			calls.append(len(changes))
			return {"applied": [c["name"] for c in changes], "failed": []}

		names = [f"ATT-{i}" for i in range(1201)]
		with mock.patch.object(acon, "_require_hr", lambda *a: None), \
				mock.patch.object(acon, "apply_edits", fake_apply):
			out = acon.recalculate(names)
		self.assertEqual(calls, [500, 500, 201])
		self.assertEqual(len(out["applied"]), 1201)


class ReleaseHeld(unittest.TestCase):
	"""Release only what was held in earlier months and not yet paid back."""

	def setUp(self):
		self.made = []
		emp = types.SimpleNamespace(name="70", company="Rinix Automation Pvt Ltd", date_of_joining="2025-01-10",
									relieving_date=None)
		emp.get = lambda k, d=None: getattr(emp, k, d)

		def get_all(dt, filters=None, pluck=None, **k):
			if filters.get("salary_component") == cded.WITHHELD:
				return [5000] if str(filters["payroll_date"][1]) > "2026-12-01" else []
			return [1000]   # released so far

		def new_doc(dt):
			d = _Doc(doctype=dt)
			self.made.append(d)
			return d

		patches = [
			mock.patch.object(cded, "_require_hr", lambda: None),
			mock.patch.object(cded, "_employee", lambda e: emp),
			mock.patch.object(cded, "_block_reason", lambda *a: None),
			mock.patch.object(cded, "_slip", lambda *a: []),
			mock.patch.object(cded.frappe, "get_all", get_all, create=True),
			mock.patch.object(cded.frappe.db, "get_value", lambda *a, **k: "Earning", create=True),
			mock.patch.object(cded.frappe, "new_doc", new_doc, create=True),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def test_balance_is_earlier_holds_minus_releases(self):
		self.assertEqual(cded.held_balance("70", "2027-01-01"), 4000)
		self.assertEqual(cded.held_balance("70", "2026-12-01"), 0)   # nothing held before December

	def test_release_up_to_balance(self):
		out = cded.release_withheld("70", "2027-01-01", "2027-01-31", 4000, "Tool kit returned")
		d = self.made[0]
		self.assertEqual((d.salary_component, d.amount, str(d.payroll_date)), (cded.RELEASED, 4000, "2027-01-01"))
		self.assertEqual(out["still_held"], 0)
		with self.assertRaises(frappe.ValidationError):
			cded.release_withheld("70", "2027-01-01", "2027-01-31", 4500, "Tool kit returned")
