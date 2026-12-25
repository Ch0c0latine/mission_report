# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""What made an invoiced quantity or amount wrong, or silently different: one test per case."""
from datetime import date

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase
from odoo.tools import html2plaintext

YEAR = 2031


class TestAnomalies(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, lang='en_US', tracking_disable=True))
        cls.company = cls.env.company
        cls.user = cls.env['res.users'].create({
            'name': 'Anomaly Employee', 'login': 'anomaly_employee_mission_report@example.com',
            'email': 'anomaly_employee_mission_report@example.com'})
        manager = cls.env['res.users'].create({
            'name': 'Anomaly Manager', 'login': 'anomaly_manager_mission_report@example.com',
            'email': 'anomaly_manager_mission_report@example.com'})
        cls.employee = cls.env['hr.employee'].create({
            'name': 'Anomaly Employee', 'company_id': cls.company.id,
            'user_id': cls.user.id, 'leave_manager_id': manager.id})
        # Hours are read on a schedule with time ranges: 8-12 and 13-17.
        cls.employee.resource_calendar_id = cls.env['resource.calendar'].create({
            'name': 'Forty hours with ranges', 'attendance_ids': [
                Command.create({'name': 'Range %s %s' % (day, start), 'dayofweek': str(day), 'hour_from': start, 'hour_to': start + 4})
                for day in range(5) for start in (8.0, 13.0)]})
        cls.partner = cls.env['res.partner'].create({'name': 'Anomaly Client'})
        cls.project = cls._project('Anomaly Mission')
        cls.env['mission.public.holiday.wizard'].create({'year': YEAR, 'company_id': cls.company.id})._generate()
        cls.service = cls._product('Assistance', 600.0)

    @classmethod
    def _project(cls, name):
        project = cls.env['project.project'].create({'name': name, 'partner_id': cls.partner.id})
        cls.env['project.task'].create({'name': 'Task', 'project_id': project.id, 'user_ids': [(6, 0, cls.user.ids)]})
        return project

    @classmethod
    def _product(cls, name, price, **vals):
        return cls.env['product.product'].create(dict({
            'name': name, 'type': 'service', 'list_price': price, 'invoice_policy': 'delivery'}, **vals))

    def _order(self, lines=None, project=None, **vals):
        project = project or self.project
        order = self.env['sale.order'].create(dict({
            'partner_id': self.partner.id,
            'order_line': [Command.create(line) for line in lines or [
                {'product_id': self.service.id, 'product_uom_qty': 100.0}]],
        }, **vals))
        order.action_confirm()
        order.project_id = project
        return order

    def _entry(self, date_from, date_to=None, project=None, **vals):
        return self.env['hr.leave'].create(dict({
            'employee_id': self.employee.id, 'project_id': (project or self.project).id,
            'request_date_from': date_from, 'request_date_to': date_to or date_from}, **vals))

    def _report(self, month):
        report = self.env['mission.activity.report'].create({'employee_id': self.employee.id, 'date_from': month})
        report.action_submit()
        report.action_validate()
        return report

    def _notes(self, record):
        return " ".join(" ".join(html2plaintext(m.body or '').split()) for m in record.message_ids)

    # -- Draft invoices and other months ------------------------------------

    def test_a_draft_made_before_the_days_are_validated_is_flagged(self):
        order = self._order()
        self._entry('2031-05-05', '2031-05-07')
        self._report('2031-05-01')
        with freeze_time('2031-06-03'):
            invoice = order._create_invoices()
        self.assertNotIn('check its quantities', self._notes(invoice))
        self._entry('2031-06-03')
        self._report('2031-06-01')
        self.assertIn('check its quantities', self._notes(invoice))

    def test_days_of_an_earlier_month_are_flagged_on_the_new_invoice(self):
        order = self._order()
        self._entry('2031-05-05', '2031-05-07')
        self._report('2031-05-01')
        with freeze_time('2031-06-03'):
            invoice = order._create_invoices()
        self.assertNotIn('other months', self._notes(invoice))
        invoice.action_post()
        # April validated late, then May complete: the invoice of June holds both.
        self._entry('2031-04-07', '2031-04-08')
        self._report('2031-04-01')
        self._entry('2031-06-03')
        self._report('2031-06-01')
        with freeze_time('2031-07-03'):
            late = order._create_invoices()
        self.assertEqual(late.invoice_line_ids.quantity, 3.0)
        notes = self._notes(late)
        self.assertIn('other months', notes)
        self.assertIn('of which 1 validated', notes)

    def test_month_concerned_survives_posting(self):
        order = self._order()
        self._entry('2031-05-05')
        self._report('2031-05-01')
        with freeze_time('2031-06-10'):
            invoice = order._create_invoices()
        self.assertEqual(invoice.mission_month, date(2031, 5, 1))
        with freeze_time('2031-06-20'):
            invoice.action_post()
        self.assertEqual(invoice.mission_month, date(2031, 5, 1))

    def test_month_concerned_around_the_turn_of_the_year(self):
        move = self.env['account.move']
        for day, month in (('2032-01-10', date(2031, 12, 1)), ('2031-12-20', date(2031, 12, 1)),
                           ('2031-12-31', date(2031, 12, 1)), ('2032-01-15', date(2031, 12, 1)),
                           ('2032-01-16', date(2032, 1, 1))):
            invoice = move.create({'move_type': 'out_invoice', 'partner_id': self.partner.id, 'invoice_date': day})
            self.assertEqual(invoice.mission_month, month, day)

    def test_a_range_over_the_turn_of_the_year(self):
        self._entry('2031-12-22', '2032-01-02')
        december = self._report('2031-12-01')
        january = self._report('2032-01-01')
        # 25 December is off; the holidays of 2032 are not entered, 1 January counts.
        self.assertEqual(december.mission_days, 7.0)
        self.assertEqual(january.mission_days, 2.0)

    # -- Days that do not reach the lines as expected ---------------------------

    def test_days_in_another_unit_are_noted_on_the_order(self):
        order = self._order()
        self._entry('2031-05-05', '2031-05-06')
        self._report('2031-05-01')
        order.mission_billing_unit = 'hour'
        self.env['mission.activity.report']._cron_sale_sync_delivered()
        self.assertIn('billed per hour', self._notes(order))
        count = len(order.message_ids)
        self.env['mission.activity.report']._cron_sale_sync_delivered()
        self.assertEqual(len(order.message_ids), count, "not repeated every night")

    def test_a_refused_write_is_noted_on_the_order(self):
        order = self._order()
        self._entry('2031-05-05')
        Line = self.env.registry['sale.order.line']
        original = Line.write

        def refuse(lines, vals):
            if 'qty_delivered' in vals:
                raise ValidationError("The order is locked.")
            return original(lines, vals)

        self.patch(Line, 'write', refuse)
        self._report('2031-05-01')
        self.assertIn('could not be written', self._notes(order))

    def test_days_outside_the_periods_of_the_lines_are_noted(self):
        order = self._order([
            {'product_id': self.service.id, 'product_uom_qty': 20.0,
             'mission_period_start': '2031-05-01', 'mission_period_end': '2031-05-31'},
            {'product_id': self.service.id, 'product_uom_qty': 20.0,
             'mission_period_start': '2031-06-01', 'mission_period_end': '2031-06-30'}])
        self._entry('2031-07-07')
        self._report('2031-07-01')
        self.assertEqual(sum(order.order_line.mapped('qty_delivered')), 1.0)
        self.assertIn('outside the period', self._notes(order))

    # -- Half days ----------------------------------------------------------------

    def test_the_half_day_product_replaces_the_chosen_service(self):
        fee = self._product('Fee per day worked', 50.0)
        half = self._product('Half day', 320.0, mission_half_day=True)
        half.mission_half_day_of_id = self.service.product_tmpl_id
        order = self._order([
            {'product_id': fee.id, 'product_uom_qty': 10.0, 'sequence': 1},
            {'product_id': self.service.id, 'product_uom_qty': 10.0, 'sequence': 2},
            {'product_id': half.id, 'product_uom_qty': 2.0, 'sequence': 3},
        ], mission_half_days=True)
        self._entry('2031-05-05', mission_duration='half')
        self._report('2031-05-01')
        delivered = {line.product_id: line.qty_delivered for line in order.order_line}
        self.assertEqual(delivered, {fee: 0.5, self.service: 0.0, half: 1.0})

    def test_half_days_are_read_on_every_day_of_the_range(self):
        self._order(mission_half_days=True, mission_date_start='2031-05-01', mission_date_end='2031-05-15')
        self._order(mission_date_start='2031-05-16', mission_date_end='2031-05-31')
        with self.assertRaises(ValidationError):
            self._entry('2031-05-15', '2031-05-16', mission_duration='half')

    def test_unticking_half_days_checks_the_entries_still_to_bill(self):
        order = self._order(mission_half_days=True)
        self._entry('2031-05-05', mission_duration='half')
        with self.assertRaises(ValidationError):
            order.mission_half_days = False
        order.mission_half_days = True
        self._report('2031-05-01')
        order.mission_half_days = False  # already in a validated report: history
        self.assertFalse(order.mission_half_days)

    # -- Hours, prorata, report figures -----------------------------------------

    def test_hours_that_are_not_whole_hundredths_add_up(self):
        order = self._order([{'product_id': self.service.id, 'product_uom_qty': 100.0,
                              'product_uom_id': self.env.ref('uom.product_uom_hour').id}],
                            mission_billing_unit='hour')
        for day in ('2031-05-05', '2031-05-06', '2031-05-07'):
            self._entry(day, mission_duration='hours', request_hour_from=8, request_hour_to=16 + 1 / 3)
        report = self._report('2031-05-01')
        self.assertEqual(report.mission_hours, 22.0)  # 3 x 7 h 20
        self.assertEqual(order.order_line.qty_delivered, 22.0)
        self.assertEqual(report._format_days(21.9999), '22')

    def test_prorata_does_not_pile_up_the_rounding_on_the_last_line(self):
        order = self._order([{'product_id': self.service.id, 'product_uom_qty': 1.0} for _i in range(6)])
        shares = [share for _line, share in order.order_line._mission_prorata(1.0)]
        self.assertAlmostEqual(sum(shares), 1.0)
        for share in shares:
            self.assertLess(abs(share - 1 / 6), 0.01)

    def test_one_mission_by_the_hour_does_not_hide_the_missing_days(self):
        self._order()
        hourly = self._project('Hourly Mission')
        self._order([{'product_id': self.service.id, 'product_uom_qty': 10.0}], project=hourly,
                    mission_billing_unit='hour')
        self._entry('2031-05-05', '2031-05-07')
        self._entry('2031-05-09', project=hourly)
        report = self._report('2031-05-01')
        self.assertEqual(report.missing_days, report.potential_days - 4.0)

    def test_an_absence_in_hours_over_several_days_is_not_counted_on_each(self):
        # A French company: Odoo's own rule for part time work needs its paid time off type.
        if 'l10n_fr_reference_leave_type' in self.company._fields:
            self.company.l10n_fr_reference_leave_type = self.env['hr.leave.type'].create(
                {'name': 'Paid time off', 'requires_allocation': False})
        kind = self.env['hr.leave.type'].create({
            'name': 'Hourly absence', 'requires_allocation': False, 'leave_validation_type': 'no_validation',
            'request_unit': 'hour'})
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id, 'holiday_status_id': kind.id, 'project_id': False,
            'request_unit_hours': True, 'request_date_from': '2031-05-05', 'request_date_to': '2031-05-06',
            'request_hour_from': 8, 'request_hour_to': 17})
        report = self._report('2031-05-01')
        self.assertAlmostEqual(report.absence_days, leave.number_of_days, places=2)

    def test_public_holidays_of_another_time_zone_stay_on_their_day(self):
        calendar = self.company.resource_calendar_id
        for zone in ('America/Cayenne', 'Asia/Tokyo'):
            self.employee.resource_calendar_id = calendar.copy({'name': zone, 'tz': zone})
            holidays = self.env['mission.activity.report']._get_public_holidays(
                self.employee, date(2031, 7, 1), date(2031, 7, 31))
            self.assertEqual(list(holidays), [date(2031, 7, 14)], zone)
