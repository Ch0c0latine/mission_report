# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""What the screens let a person do, and what the server refuses."""
from datetime import date

from freezegun import freeze_time
from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'mission_report')
class TestErgonomics(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, lang='en_US', tz='UTC'))
        cls.company = cls.env.company
        # The type of a time off is "work entry type" from Odoo 20 on.
        cls.type_field = 'work_entry_type_id' if 'work_entry_type_id' in cls.env['hr.leave']._fields \
            else 'holiday_status_id'
        cls.type_model = cls.env['hr.leave']._fields[cls.type_field].comodel_name
        # From Odoo 20 on, a user reads the time off types through the "Time Off / Employee" group, which every
        # new user gets by default.
        groups = 'base.group_user'
        if cls.env.ref('hr_holidays.group_hr_holidays_employee', raise_if_not_found=False):
            groups += ',hr_holidays.group_hr_holidays_employee'
        cls.user = new_test_user(cls.env, 'ergo_employee_mission_report', groups=groups, name='Ergo Employee')
        cls.manager = new_test_user(
            cls.env, 'ergo_manager_mission_report', name='Ergo Manager',
            groups='base.group_user,hr_holidays.group_hr_holidays_responsible')
        cls.employee = cls.env['hr.employee'].create({
            'name': 'Ergo Employee', 'company_id': cls.company.id, 'user_id': cls.user.id,
            'leave_manager_id': cls.manager.id, 'tz': 'UTC'})
        cls.client_partner = cls.env['res.partner'].create({'name': 'Ergo Client'})
        cls.project = cls._project('Ergo Project')
        cls.other_project = cls._project('Ergo Other Project')

    @classmethod
    def _project(cls, name):
        project = cls.env['project.project'].create({'name': name, 'partner_id': cls.client_partner.id})
        cls.env['project.task'].create({
            'name': 'Task', 'project_id': project.id, 'user_ids': [Command.set(cls.user.ids)]})
        return project

    def _entry(self, start='2026-11-02', end=None, **values):
        return self.env['hr.leave'].with_user(self.user).create(dict({
            'employee_id': self.employee.id, 'project_id': self.project.id,
            'request_date_from': start, 'request_date_to': end or start}, **values))

    def _report(self, month='2026-11-01'):
        return self.env['mission.activity.report'].with_user(self.user).create({
            'employee_id': self.employee.id, 'date_from': month})

    def _type(self, name, allocation):
        values = {'name': name, 'requires_allocation': allocation, 'leave_validation_type': 'no_validation'}
        if self.type_model == 'hr.work.entry.type':
            values.update(code=name.upper().replace(' ', '_'), count_as='absence')
        return self.env[self.type_model].create(values)

    def _activities(self, report):
        return self.env['mail.activity'].search([
            ('res_model', '=', 'mission.activity.report'), ('res_id', '=', report.id)])

    def _arch(self, model, xmlid, user, view_type='form', lang='en_US'):
        view = self.env.ref(xmlid)
        arch = self.env[model].with_user(user).with_context(lang=lang).get_view(view.id, view_type)['arch']
        return etree.fromstring(arch)

    # -- F1: an entry is changed or deleted while the report is a draft ---------

    def test_free_mission_entry_is_modified_and_deleted_by_its_employee(self):
        entry = self._entry()
        self.assertEqual(entry.state, 'validate')
        self.assertTrue(entry.with_user(self.user).mission_editable)
        entry.with_user(self.user).write({'request_date_from': '2026-11-03', 'request_date_to': '2026-11-03'})
        self.assertEqual(entry.request_date_from, date(2026, 11, 3))
        entry.with_user(self.user).unlink()
        self.assertFalse(entry.exists())

    def test_submitted_month_is_refused_until_the_employee_takes_the_report_back(self):
        entry = self._entry()
        report = self._report()
        report.action_submit()
        self.assertFalse(entry.with_user(self.user).mission_editable)
        self.assertIn('Back to draft', entry.with_user(self.user).mission_locked_message)
        with self.assertRaises(UserError):
            entry.with_user(self.user).write({'request_date_from': '2026-11-03', 'request_date_to': '2026-11-03'})
        with self.assertRaises(UserError):
            entry.with_user(self.user).unlink()
        with self.assertRaises(UserError):
            entry.with_user(self.user)._action_user_cancel('no')
        report.action_reset_to_draft()
        self.assertEqual(report.state, 'draft')
        entry.with_user(self.user).unlink()
        self.assertFalse(entry.exists())

    def test_entry_is_not_added_to_a_submitted_month(self):
        self._entry()
        report = self._report()
        report.action_submit()
        with self.assertRaisesRegex(UserError, "Back to draft"), self.cr.savepoint():
            self._entry('2026-11-03')
        officer = new_test_user(self.env, 'ergo_officer_mission_report',
                                groups='base.group_user,hr_holidays.group_hr_holidays_user')
        self.assertTrue(self.env['hr.leave'].with_user(officer).create({
            'employee_id': self.employee.id, 'project_id': self.project.id,
            'request_date_from': '2026-11-04', 'request_date_to': '2026-11-04'}))
        report.with_user(self.user).action_reset_to_draft()
        self.assertTrue(self._entry('2026-11-03'))

    def test_entry_cannot_be_moved_onto_a_submitted_month(self):
        self._report('2026-10-01').action_submit()
        entry = self._entry()
        with self.assertRaises(UserError):
            entry.with_user(self.user).write({'request_date_from': '2026-10-05', 'request_date_to': '2026-10-05'})

    def test_validated_report_is_not_taken_back_by_the_employee(self):
        report = self._report()
        report.action_submit()
        report.with_user(self.manager).action_validate()
        with self.assertRaises(AccessError):
            report.action_reset_to_draft()

    def test_approved_mission_does_not_become_a_time_off(self):
        entry = self._entry()
        kind = self._type('Ergo Unpaid', False)
        with self.assertRaises(UserError):
            entry.with_user(self.user).write({'project_id': False, self.type_field: kind.id})

    def test_changing_the_mission_in_the_form_keeps_the_type_of_entry(self):
        entry = self._entry()
        activity = entry[self.type_field]
        with Form(entry.with_user(self.user), view='hr_holidays.hr_leave_view_form') as form:
            form.project_id = self.other_project
        self.assertEqual(entry.project_id, self.other_project)
        self.assertEqual(entry[self.type_field], activity)

    # -- refusals (F1, B3) -------------------------------------------------------------

    def test_entry_without_mission_nor_time_off_says_so(self):
        with self.assertRaisesRegex(UserError, 'mission or a time off'):
            self.env['hr.leave'].with_user(self.user).create({
                'employee_id': self.employee.id, 'project_id': False, self.type_field: False,
                'request_date_from': '2026-11-02', 'request_date_to': '2026-11-02'})

    # -- F4, F5 -------------------------------------------------------------

    def test_validate_button_is_for_those_who_can_validate(self):
        report = self._report()
        report.action_submit()
        self.assertFalse(report.can_validate)
        self.assertTrue(report.can_reset)
        self.assertTrue(report.with_user(self.manager).can_validate)
        with self.assertRaises(AccessError):
            report.action_validate()
        arch = self._arch('mission.activity.report', 'mission_report.mission_activity_report_view_form', self.user)
        button = arch.xpath("//button[@name='action_validate_checked']")[0]
        self.assertIn('can_validate', button.get('invisible'))

    def test_public_holidays_button_is_for_time_off_managers(self):
        xmlid = 'mission_report.mission_activity_report_view_form'
        path = "//button[@name='action_generate_holidays']"
        self.assertFalse(self._arch('mission.activity.report', xmlid, self.user).xpath(path))
        self.assertTrue(self._arch('mission.activity.report', xmlid, self.env.ref('base.user_admin')).xpath(path))
        with self.assertRaises(AccessError):
            self._report('2040-01-01').action_generate_holidays()

    # -- F6: one activity for the manager ---------------------------------------

    def test_submission_asks_the_manager_once_without_email(self):
        self.manager.notification_type = 'email'
        report = self._report()
        mails = self.env['mail.mail'].search_count([])
        report.action_submit()
        activities = self._activities(report)
        self.assertEqual(activities.user_id, self.manager)
        self.assertEqual(len(activities), 1)
        self.company.mission_reminder_day = 1
        self.env['mission.activity.report']._cron_remind(today=date(2099, 1, 15))
        self.assertEqual(len(self._activities(report)), 1)
        self.assertEqual(self.env['mail.mail'].search_count([]), mails)

        report.with_user(self.manager).action_reset_to_draft()
        self.assertFalse(self._activities(report))
        report.action_submit()
        self.assertEqual(len(self._activities(report)), 1)
        report.action_reset_to_draft()
        self.assertFalse(self._activities(report))
        report.action_submit()
        self.assertEqual(len(self._activities(report)), 1)
        report.with_user(self.manager).action_validate()
        self.assertFalse(self._activities(report))
        self.assertEqual(self.env['mail.mail'].search_count([]), mails)

    # -- F8 -----------------------------------------------------------------

    def _time_off_form(self):
        form = Form(self.env['hr.leave'].with_user(self.user), view='hr_holidays.hr_leave_view_form')
        form.entry_type = 'leave'
        return form

    def test_no_time_off_type_is_chosen_without_days_left(self):
        self._type('Ergo Unpaid', False)
        self._type('Ergo Paid', True)
        form = self._time_off_form()
        self.assertEqual(form.entry_type, 'leave')
        self.assertFalse(form[self.type_field])
        self.assertTrue(form.mission_no_leave_right)

    def test_first_type_with_days_left_is_chosen(self):
        self._type('Ergo Unpaid', False)
        kind = self._type('Ergo Paid', True)
        allocation = self.env['hr.leave.allocation'].create({
            'name': 'Days', self.type_field: kind.id, 'employee_id': self.employee.id,
            'number_of_days': 10, 'date_from': '2026-01-01'})
        allocation.action_approve()
        form = self._time_off_form()
        self.assertEqual(form[self.type_field], kind)
        self.assertFalse(form.mission_no_leave_right)

    def test_the_lock_names_the_status_of_the_report_in_the_language_of_the_user(self):
        self.env['res.lang']._activate_lang('fr_FR')
        self.env['ir.module.module']._load_module_terms(['mission_report'], ['fr_FR'])
        entry = self._entry()
        self._report().action_submit()
        reason = entry.with_context(lang='fr_FR')._mission_lock_reason()
        self.assertIn("(soumis)", reason)

    def test_the_year_follows_the_month_picked(self):
        Report = self.env['mission.activity.report']
        self.assertEqual(Report._closest_year(10, date(2026, 12, 15)), 2026)
        self.assertEqual(Report._closest_year(1, date(2026, 12, 15)), 2027)
        self.assertEqual(Report._closest_year(12, date(2027, 1, 15)), 2026)
        with freeze_time('2026-12-15'):
            self._report('2026-12-01')
            form = Form(Report.with_user(self.user))
            self.assertEqual((form.report_month, form.report_year), ('1', '2027'))
            form.report_month = '10'
            self.assertEqual(form.report_year, '2026')
            form.report_month = '1'
            self.assertEqual(form.report_year, '2027')
            # A year chosen by hand stays.
            form.report_year = '2025'
            form.report_month = '3'
            self.assertEqual(form.report_year, '2025')

    # -- the month overview read by an employee who is not a time off officer ----

    def test_the_overview_names_the_mission_of_an_ordinary_employee(self):
        leave = self._entry('2026-11-02', '2026-11-05')
        row = self.env['hr.leave.report.calendar'].with_user(self.user).with_context(short_name=True).search(
            [('employee_id', '=', self.employee.id), ('request_date_from', '=', leave.request_date_from)])
        self.assertTrue(row.display_name.startswith('Ergo Project'), row.display_name)

    def test_the_list_of_calculations_has_one_column_named_order(self):
        arch = etree.fromstring(self.env['mission.margin'].get_view(
            self.env.ref('mission_report.mission_margin_view_list').id, 'list')['arch'])
        fields = self.env['mission.margin']._fields
        labels = [node.get('string') or fields[node.get('name')].string for node in arch.xpath("//field")
                  if not node.get('column_invisible')]
        self.assertEqual(len(labels), len(set(labels)), labels)

    def test_the_year_of_the_holidays_has_no_thousands_separator(self):
        arch = self.env.ref('mission_report.mission_public_holiday_wizard_view_form').arch
        self.assertIn('enable_formatting', etree.fromstring(arch).xpath("//field[@name='year']")[0].get('options'))
