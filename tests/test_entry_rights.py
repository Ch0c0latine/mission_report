# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from datetime import date, datetime

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user

YEAR = 2031


class TestEntryRights(TransactionCase):
    """What an employee changes on their own entries and reports."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        groups = 'base.group_user'
        if cls.env.ref('hr_holidays.group_hr_holidays_employee', raise_if_not_found=False):
            groups += ',hr_holidays.group_hr_holidays_employee'
        cls.user, cls.other, cls.manager = (
            new_test_user(cls.env, 'rights_%s_mission_report' % name, groups=groups)
            for name in ('employee', 'other', 'manager'))
        Employee = cls.env['hr.employee']
        cls.employee = Employee.create({
            'name': 'Rights Employee', 'user_id': cls.user.id, 'leave_manager_id': cls.manager.id})
        cls.colleague = Employee.create({
            'name': 'Rights Other', 'user_id': cls.other.id, 'leave_manager_id': cls.manager.id})
        cls.client = cls.env['res.partner'].create({'name': 'Rights Client'})
        cls.project, cls.second, cls.foreign = cls.env['project.project'].create([
            {'name': name, 'partner_id': cls.client.id} for name in ('Rights A', 'Rights B', 'Rights C')])
        for project, users in ((cls.project, cls.user), (cls.second, cls.user), (cls.foreign, cls.other)):
            cls.env['project.task'].create({
                'name': 'Task', 'project_id': project.id, 'user_ids': [Command.set(users.ids)]})

    def _entry(self, day='2031-03-03', **vals):
        entry = self.env['hr.leave'].with_user(self.user).create(dict({
            'employee_id': self.employee.id, 'project_id': self.project.id,
            'request_date_from': day, 'request_date_to': day}, **vals))
        self.assertEqual(entry.state, 'validate')
        return entry

    def _foreign_attachment(self):
        return self.env['ir.attachment'].create({
            'name': 'other.txt', 'raw': b'other', 'res_model': 'res.partner', 'res_id': self.client.id})

    def _refused(self, entry, vals):
        with self.assertRaises(UserError):
            entry.with_user(self.user).write(vals)
            self.env.flush_all()

    def test_form_of_a_free_approved_entry_still_saves(self):
        entry = self._entry()
        view = 'hr_holidays.hr_leave_view_form'
        with Form(entry.with_user(self.user), view) as form:
            form.request_date_from = date(2031, 3, 4)
            form.request_date_to = date(2031, 3, 5)
            form.project_id = self.second
            form.name = "Moved"
        self.assertEqual(entry.project_id, self.second)
        self.assertEqual(entry.request_date_from, date(2031, 3, 4))
        self.assertEqual(entry.number_of_days, 2)
        self.assertEqual(entry.sudo().private_name, "Moved")
        self.assertEqual(entry.state, 'validate')

    def test_form_of_a_free_entry_in_hours_still_saves(self):
        service = self.env['product.product'].create({'name': 'Rights hour', 'type': 'service'})
        order = self.env['sale.order'].create({
            'partner_id': self.client.id, 'mission_billing_unit': 'hour', 'project_id': self.second.id,
            'order_line': [Command.create({'product_id': service.id, 'product_uom_qty': 10.0})]})
        order.action_confirm()
        entry = self._entry('2031-03-17')
        with Form(entry.with_user(self.user), 'hr_holidays.hr_leave_view_form') as form:
            form.project_id = self.second
            form.mission_duration = 'hours'
            form.request_date_hour_from = datetime(2031, 3, 17, 9, 0)
            form.request_date_hour_to = datetime(2031, 3, 17, 11, 0)
        self.assertEqual((entry.mission_duration, entry.number_of_hours), ('hours', 2.0))
        with Form(entry.with_user(self.user), 'hr_holidays.hr_leave_view_form') as form:
            form.mission_duration = 'half'
        self.assertEqual(entry.mission_duration, 'half')

    def test_the_employee_still_deletes_a_refused_entry(self):
        entry = self._entry('2031-03-20')
        entry.sudo().write({'state': 'refuse'})
        entry.with_user(self.user).unlink()
        self.assertFalse(entry.exists())

    def test_another_record_keeps_the_rights_of_the_employee_on_attachments(self):
        entry = self._entry()
        attachment = self._foreign_attachment()
        for command in (Command.update(attachment.id, {'name': 'changed.txt'}), Command.delete(attachment.id),
                        Command.link(attachment.id)):
            self._refused(entry, {'attachment_ids': [command]})
        self.assertEqual(attachment.exists().name, 'other.txt')
        self.assertEqual((attachment.res_model, attachment.res_id), ('res.partner', self.client.id))

    def test_another_record_keeps_the_rights_of_the_employee_on_messages(self):
        entry = self._entry()
        message = self.client.message_post(body="kept")
        self._refused(entry, {'message_ids': [Command.delete(message.id)]})
        self.assertTrue(message.exists())
        self._refused(entry, {'message_follower_ids': [Command.create({
            'res_model': 'res.partner', 'res_id': self.client.id, 'partner_id': self.other.partner_id.id})]})
        self.assertNotIn(self.other.partner_id, self.client.message_partner_ids)

    def test_a_mission_of_someone_else_is_not_taken(self):
        entry = self._entry()
        self._refused(entry, {'project_id': self.foreign.id})
        self.assertEqual(entry.project_id, self.project)

    def test_the_employee_does_not_set_the_durations(self):
        hours = self._entry('2031-03-10').number_of_hours
        forged = {'number_of_hours': 99.0, 'number_of_days': 12.0}
        entry = self._entry('2031-03-11', **forged)
        self.assertEqual((entry.number_of_days, entry.number_of_hours), (1.0, hours))
        entry.with_user(self.user).write(dict(forged))
        self.env.flush_all()
        self.assertEqual((entry.number_of_days, entry.number_of_hours), (1.0, hours))
        other = self.env['hr.leave'].with_user(self.user).with_context(
            default_number_of_hours=99.0, default_number_of_days=12.0).create({
                'employee_id': self.employee.id, 'project_id': self.project.id,
                'request_date_from': '2031-03-12', 'request_date_to': '2031-03-12'})
        self.assertEqual((other.number_of_days, other.number_of_hours), (1.0, hours))

    def test_the_employee_does_not_set_the_durations_of_a_waiting_entry(self):
        entry = self._entry('2031-03-13')
        hours = entry.number_of_hours
        entry.sudo().write({'state': 'confirm'})
        entry.with_user(self.user).write({'number_of_hours': 99.0, 'number_of_days': 12.0})
        self.env.flush_all()
        self.assertEqual((entry.number_of_days, entry.number_of_hours), (1.0, hours))

    def _report(self):
        return self.env['mission.activity.report'].with_user(self.user).create({
            'employee_id': self.employee.id, 'date_from': '%s-03-01' % YEAR})

    def test_the_employee_keeps_their_report(self):
        report = self._report()
        with self.assertRaises(AccessError):
            report.write({'employee_id': self.colleague.id})
        self.assertEqual(report.sudo().employee_id, self.employee)
        report.write({'employee_id': self.employee.id, 'comment': "Same"})

    def test_the_manager_gives_a_report_to_another_employee(self):
        report = self._report()
        report.with_user(self.manager).write({'employee_id': self.colleague.id})
        self.assertEqual(report.sudo().employee_id, self.colleague)

    def test_the_defaults_of_the_context_do_not_set_the_status_of_a_report(self):
        Report = self.env['mission.activity.report'].with_user(self.user)
        with self.assertRaises(UserError):
            Report.with_context(default_state='validated', default_snapshot={'forged': True}).create({
                'employee_id': self.employee.id, 'date_from': '%s-04-01' % YEAR})
        report = Report.with_context(default_date_from='%s-05-20' % YEAR).create({'employee_id': self.employee.id})
        self.assertEqual(report.date_from, date(YEAR, 5, 1))

    def _note(self, user):
        report = self._report().sudo()
        return self.env['mission.activity.report.note'].create(
            {'report_id': report.id, 'date': date(2031, 3, 5), 'note': "Note"}).with_user(user)

    def test_the_information_per_day_follows_its_report(self):
        note = self._note(self.other)
        portal = new_test_user(self.env, 'rights_portal_mission_report', groups='base.group_portal')
        Note = self.env['mission.activity.report.note']
        for user in (self.other, portal):
            with self.assertRaises(AccessError):
                note.with_user(user).read(['note'])
            with self.assertRaises(AccessError):
                note.with_user(user).write({'note': "Changed"})
            with self.assertRaises(AccessError):
                Note.with_user(user).create({'report_id': note.report_id.id, 'date': date(2031, 3, 6), 'note': "New"})
            with self.assertRaises(AccessError):
                note.with_user(user).unlink()
        self.assertFalse(Note.with_user(self.other).search([('id', '=', note.id)]))
        for user in (self.user, self.manager):
            self.env.invalidate_all()
            note.with_user(user).write({'note': user.login})
            self.assertEqual(note.with_user(user).note, user.login)
            Note.with_user(user).create(
                {'report_id': note.report_id.id, 'date': date(2031, 3, 7), 'note': "Added"}).unlink()

    def test_a_window_belongs_to_who_opened_it(self):
        report = self._report().sudo()
        for model, vals in (('mission.activity.report.export', {'report_ids': [Command.set(report.ids)]}),
                            ('mission.activity.report.validation', {'report_id': report.id})):
            if model == 'mission.activity.report.export':
                vals['template_id'] = self.env['mission.activity.report.template'].search([], limit=1).id
            window = self.env[model].with_user(self.user).create(vals)
            self.env.invalidate_all()
            with self.assertRaises(AccessError):
                window.with_user(self.other).read(['create_date'])
                self.env[model].with_user(self.other).browse(window.id).check_access('read')

    def test_quota_adjustments_are_read_by_who_manages_them(self):
        with self.assertRaises(AccessError):
            self.env['mission.igd.adjustment'].with_user(self.user).search([])

    def test_a_sheet_does_not_link_an_order_its_user_cannot_change(self):
        manager = new_test_user(self.env, 'rights_projects_mission_report',
                                groups='base.group_user,project.group_project_manager')
        order = self.env['sale.order'].create({'partner_id': self.client.id})
        self.env['mission.margin'].with_user(manager).create({'order_id': order.id, 'project_id': self.project.id})
        self.assertFalse(order.project_id)

    def test_a_sheet_links_an_order_its_user_changes(self):
        seller = new_test_user(self.env, 'rights_seller_mission_report',
                               groups='base.group_user,sales_team.group_sale_manager')
        order = self.env['sale.order'].create({'partner_id': self.client.id})
        self.env['mission.margin'].with_user(seller).create({'order_id': order.id, 'project_id': self.project.id})
        self.assertEqual(order.project_id, self.project)

    def test_a_context_of_the_client_does_not_approve_an_entry(self):
        leave_type = self.env['hr.leave']._get_default_activity_leave_type()
        leave_type.sudo().leave_validation_type = 'hr'
        entry = self.env['hr.leave'].with_user(self.user).with_context(leave_fast_create=True).create({
            'employee_id': self.employee.id, 'project_id': self.project.id,
            'request_date_from': '2031-03-24', 'request_date_to': '2031-03-24'})
        self.assertEqual(entry.state, 'confirm')
        with self.assertRaises(UserError):
            entry.with_context(leave_fast_create=True).write({'state': 'validate'})
            self.env.flush_all()
        self.assertEqual(entry.sudo().state, 'confirm')

    def test_sheets_and_templates_stay_in_their_companies(self):
        first = self.env.company
        second = self.env['res.company'].create({'name': 'Rights second company'})
        both = new_test_user(self.env, 'rights_both_mission_report',
                             groups='base.group_user,sales_team.group_sale_manager,hr_holidays.group_hr_holidays_manager',
                             company_id=first.id, company_ids=[Command.set((first | second).ids)])
        Template = self.env['mission.activity.report.template']
        Margin = self.env['mission.margin']
        templates = Template.create([
            {'name': 'Rights %s' % name, 'kind': 'internal', 'company_id': company}
            for name, company in (('first', first.id), ('second', second.id), ('shared', False))])
        sheets = Margin.create([{'company_id': first.id}, {'company_id': second.id}])
        for companies, seen_templates, seen_sheets in (
                (first | second, templates, sheets),
                (first, templates[0] | templates[2], sheets[0])):
            context = {'allowed_company_ids': companies.ids}
            self.env.invalidate_all()
            self.assertEqual(Template.with_user(both).with_context(context).search(
                [('id', 'in', templates.ids)]), seen_templates.sorted(lambda t: (t.sequence, t.id)))
            found = Margin.with_user(both).with_context(context).search([('id', 'in', sheets.ids)])
            self.assertEqual(sorted(found.ids), sorted(seen_sheets.ids))
        for child in ('month_ids', 'igd_line_ids'):
            lines = sheets[1].sudo()[child]
            if lines:
                with self.assertRaises(AccessError):
                    lines[:1].with_user(both).with_context(allowed_company_ids=first.ids).read(['margin_id'])
                    lines[:1].with_user(both).with_context(allowed_company_ids=first.ids).check_access('read')
