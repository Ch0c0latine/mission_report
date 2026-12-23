# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import Command
from odoo.tests.common import TransactionCase

# Same year as the activity report tests: it holds no real entry.
YEAR = 2031


class TestSaleDelivery(TransactionCase):
    """Validated reports set the delivered days of the mission's order line."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        user = cls.env['res.users'].create({
            'name': 'Sale Employee', 'login': 'sale_employee_mission_report@example.com',
            'email': 'sale_employee_mission_report@example.com'})
        manager = cls.env['res.users'].create({
            'name': 'Sale Manager', 'login': 'sale_manager_mission_report@example.com',
            'email': 'sale_manager_mission_report@example.com'})
        cls.employee = cls.env['hr.employee'].create({
            'name': 'Sale Employee', 'company_id': cls.company.id,
            'user_id': user.id, 'leave_manager_id': manager.id})
        cls.client_a = cls.env['res.partner'].create({'name': 'A Client'})
        cls.client_b = cls.env['res.partner'].create({'name': 'B Client'})
        cls.project_a = cls.env['project.project'].create({'name': 'Project A', 'partner_id': cls.client_a.id})
        cls.project_b = cls.env['project.project'].create({'name': 'Project B', 'partner_id': cls.client_b.id})
        for project in (cls.project_a, cls.project_b):
            cls.env['project.task'].create({
                'name': 'Task', 'project_id': project.id, 'user_ids': [(6, 0, user.ids)]})
        cls.env['mission.public.holiday.wizard'].create({
            'year': YEAR, 'company_id': cls.company.id})._generate()
        # May 2031: 9 working days for A (8 May is off), 2 for B.
        cls._entry(cls.project_a, '2031-05-05', '2031-05-16')
        cls._entry(cls.project_b, '2031-05-26', '2031-05-27')
        cls.report = cls.env['mission.activity.report'].create({
            'employee_id': cls.employee.id, 'date_from': '2031-05-17'})
        cls.service = cls.env['product.product'].create({
            'name': 'Assistance jours', 'type': 'service', 'list_price': 500.0,
            'invoice_policy': 'delivery'})
        cls.order = cls.env['sale.order'].create({
            'partner_id': cls.client_a.id,
            'order_line': [Command.create({'product_id': cls.service.id, 'product_uom_qty': 40.0})],
        })
        cls.order.action_confirm()
        cls.line = cls.order.order_line
        cls.project_a.sale_line_id = cls.line

    @classmethod
    def _entry(cls, project, date_from, date_to):
        return cls.env['hr.leave'].create({
            'employee_id': cls.employee.id, 'project_id': project.id,
            'request_date_from': date_from, 'request_date_to': date_to})

    def _validate(self, report):
        report.action_submit()
        report.action_validate()

    def test_validated_days_become_delivered(self):
        self.assertEqual(self.line.qty_delivered, 0.0)
        self._validate(self.report)
        self.assertEqual(self.line.qty_delivered, 9.0)

    def test_reset_takes_the_days_back(self):
        self._validate(self.report)
        self.report.action_reset_to_draft()
        self.assertEqual(self.line.qty_delivered, 0.0)

    def test_other_missions_are_left_alone(self):
        order = self.env['sale.order'].create({
            'partner_id': self.client_b.id,
            'order_line': [Command.create({'product_id': self.service.id, 'product_uom_qty': 10.0})],
        })
        order.action_confirm()
        self.project_b.sale_line_id = order.order_line
        self._validate(self.report)
        self.assertEqual(order.order_line.qty_delivered, 2.0)
        self.assertEqual(self.line.qty_delivered, 9.0)

    def test_invoice_takes_the_new_days_only(self):
        self._validate(self.report)
        invoice = self.order._create_invoices()
        invoice.action_post()
        self.assertEqual(self.line.qty_invoiced, 9.0)
        other = self.env['mission.activity.report'].create({
            'employee_id': self.employee.id, 'date_from': '2031-06-01'})
        self._entry(self.project_a, '2031-06-03', '2031-06-05')
        self._validate(other)
        self.assertEqual(self.line.qty_delivered, 12.0)
        self.assertEqual(self.line.qty_to_invoice, 3.0)

    def test_a_quantity_corrected_by_hand_is_kept_by_the_nightly_synchronisation(self):
        """A day offered: the line keeps the quantity a person typed, the cron and the validation leave it."""
        self._validate(self.report)
        self.assertEqual(self.line.qty_delivered, 9.0)
        self.assertFalse(self.line.mission_qty_manual)
        self.line.write({'qty_delivered': 8.0})  # one day offered, as the form does
        self.assertTrue(self.line.mission_qty_manual)
        self.env['mission.activity.report']._cron_sale_sync_delivered()
        self.assertEqual(self.line.qty_delivered, 8.0)
        # Unticked, the line goes back to the validated days.
        self.line.mission_qty_manual = False
        self.env['mission.activity.report']._cron_sale_sync_delivered()
        self.assertEqual(self.line.qty_delivered, 9.0)
        self.assertFalse(self.line.mission_qty_manual, "the synchronisation does not flag the line")

    def _shared_line(self):
        """Project B on the line of A, entered and reported by a second employee."""
        user = self.env['res.users'].create({
            'name': 'Second Employee', 'login': 'second_employee_mission_report@example.com',
            'email': 'second_employee_mission_report@example.com'})
        employee = self.env['hr.employee'].create({
            'name': 'Second Employee', 'company_id': self.company.id, 'user_id': user.id})
        self.project_b.sale_line_id = self.line
        self.env['project.task'].create({
            'name': 'Task', 'project_id': self.project_b.id, 'user_ids': [(6, 0, user.ids)]})
        entry = self.env['hr.leave'].create({
            'employee_id': employee.id, 'project_id': self.project_b.id,
            'request_date_from': '2031-05-19', 'request_date_to': '2031-05-21'})
        report = self.env['mission.activity.report'].create({'employee_id': employee.id, 'date_from': '2031-05-01'})
        return entry, report

    def test_a_shared_line_takes_the_days_of_all_its_missions(self):
        entry, second = self._shared_line()
        self._validate(self.report)  # 9 days of A, 2 of B
        self.assertEqual(self.line.qty_delivered, 11.0)
        notes = self.order.message_ids
        self._validate(second)  # 3 days of B
        self.assertEqual(self.line.qty_delivered, 14.0)
        self.assertIn('Project B', (self.order.message_ids - notes).body, "said on the order")
        self.env['mission.activity.report']._cron_sale_sync_delivered()
        self.assertEqual(self.line.qty_delivered, 14.0)
        second.action_reset_to_draft()
        self.assertEqual(self.line.qty_delivered, 11.0)
        entry.request_date_to = '2031-05-20'  # modified, then validated again
        self._validate(second)
        self.assertEqual(self.line.qty_delivered, 13.0)
        second.action_reset_to_draft()
        entry.unlink()
        self._validate(second)
        self.assertEqual(self.line.qty_delivered, 11.0)
        self.report.action_reset_to_draft()
        self.assertEqual(self.line.qty_delivered, 0.0)

    def test_a_shared_line_partly_invoiced(self):
        _entry, second = self._shared_line()
        self._validate(self.report)
        invoice = self.order._create_invoices()
        invoice.action_post()
        self.assertEqual(self.line.qty_invoiced, 11.0)
        self._validate(second)
        self.assertEqual(self.line.qty_delivered, 14.0)
        self.assertEqual(self.line.qty_to_invoice, 3.0)

    def test_a_shared_line_corrected_by_hand_is_left(self):
        _entry, second = self._shared_line()
        self._validate(self.report)
        self.line.write({'qty_delivered': 8.0})
        self._validate(second)
        self.env['mission.activity.report']._cron_sale_sync_delivered()
        self.assertEqual(self.line.qty_delivered, 8.0)

    def _second_line(self, product, quantity):
        """A second line on the order, for the mission of B."""
        line = self.env['sale.order.line'].create({
            'order_id': self.order.id, 'product_id': product.id, 'product_uom_qty': quantity})
        entry, second = self._shared_line()
        self.project_b.sale_line_id = line
        return line, second

    def test_two_missions_on_two_lines_of_one_product_count_each_day_once(self):
        self.line.product_uom_qty = 5.0
        line, second = self._second_line(self.service, 5.0)
        self._validate(self.report)  # 9 days of A, 2 of B
        self._validate(second)  # 3 days of B
        self.assertEqual(self.line.qty_delivered + line.qty_delivered, 14.0)
        self.assertEqual(self.line.qty_delivered, 7.0)
        self.assertEqual(line.qty_delivered, 7.0)

    def test_two_missions_with_a_line_and_a_service_each_keep_their_days(self):
        other = self.env['product.product'].create({
            'name': 'Other service', 'type': 'service', 'invoice_policy': 'delivery'})
        line, second = self._second_line(other, 5.0)
        self._validate(self.report)
        self._validate(second)
        self.assertEqual(self.line.qty_delivered, 9.0)  # A
        self.assertEqual(line.qty_delivered, 5.0)  # B: 2 + 3
