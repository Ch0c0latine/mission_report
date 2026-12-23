# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Uninstallation: Time Off comes back as Odoo wrote it, and the module can be installed again."""
from odoo import release
from odoo.tests.common import TransactionCase

from ..hooks import take_back_entry_type
from ..uninstall import keep_entry_type, uninstall_hook

MENUS = {
    'menu_hr_holidays_my_leaves': 'menu_hr_holidays_root',
    'menu_hr_holidays_dashboard': 'menu_hr_holidays_root',
    'menu_hr_holidays_management': 'menu_hr_holidays_root',
    'menu_hr_holidays_report': 'menu_hr_holidays_root',
    'menu_hr_holidays_configuration': 'menu_hr_holidays_root',
    'hr_leave_menu_my': 'menu_hr_holidays_my_leaves',
    'menu_open_department_leave_approve': 'menu_hr_holidays_management',
}


class TestUninstall(TransactionCase):

    def _native(self, name):
        return self.env.ref('hr_holidays.%s' % name).with_context(lang='en_US')

    def test_time_off_comes_back(self):
        uninstall_hook(self.env)
        self.env.invalidate_all()
        for name, parent in MENUS.items():
            # Odoo 20 no longer writes this menu: the module's own one is removed.
            if name == 'hr_leave_menu_my' and release.version_info[0] >= 20:
                self.assertFalse(self.env.ref('hr_holidays.%s' % name, raise_if_not_found=False), name)
                continue
            self.assertEqual(self._native(name).parent_id, self._native(parent), name)
        self.assertEqual(self._native('menu_hr_holidays_my_leaves').name, 'My Time')
        self.assertEqual(self._native('menu_hr_holidays_report').name, 'Reporting')
        self.assertEqual(self._native('hr_leave_action_my').name, 'My Time Off')
        self.assertEqual(self._native('hr_leave_action_action_approve_department').name, 'All Time Off')
        self.assertIn('waiting_for_me', self._native('hr_leave_action_action_approve_department').context)
        self.assertEqual(self._native('action_hr_holidays_dashboard').name, 'All Time Off')
        self.assertEqual(self._native('hr_leave_report_calendar_view').priority, 16)
        self.assertFalse(self.env.ref('mission_report.embedded_action_project_entries_tasks',
                                      raise_if_not_found=False))

    def test_entry_type_is_taken_back(self):
        entry_type = self.env.ref('mission_report.hr_leave_type_activite')
        keep_entry_type(self.env)
        self.assertFalse(self.env.ref('mission_report.hr_leave_type_activite', raise_if_not_found=False))
        take_back_entry_type(self.env)
        self.assertEqual(self.env.ref('mission_report.hr_leave_type_activite'), entry_type)

    def test_reading_the_type_again_leaves_the_entries_alone(self):
        entry_type = self.env.ref('mission_report.hr_leave_type_activite').with_context(lang=None)
        project = self.env['project.project'].create({'name': 'Uninstall'})
        user = self.env.ref('base.user_admin')
        employee = user.employee_id or self.env['hr.employee'].create({'name': 'Uninstall', 'user_id': user.id})
        self.env['project.task'].create({'name': 'Uninstall', 'project_id': project.id, 'user_ids': user.ids})
        self.env['hr.leave'].create({
            'employee_id': employee.id, 'project_id': project.id,
            'request_date_from': '2026-11-03', 'request_date_to': '2026-11-03'})
        self.env.flush_all()
        entry_type._load_records_write({'name': 'Activity', 'request_unit': 'hour', 'active': False})
        for name in ('date_from', 'number_of_days', 'request_unit_half'):
            self.assertFalse(self.env.records_to_compute(self.env['hr.leave']._fields[name]), name)
