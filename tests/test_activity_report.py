# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
import io
from datetime import date

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

from odoo.addons.mission_report.models.public_holiday_wizard import easter_sunday

# Tests run on a copy of real data: 2031 holds no real entry, and creating
# public holidays re-evaluates every entry they overlap.
YEAR = 2031


class TestActivityReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # These tests read the French texts of the module.
        cls.env['res.lang']._activate_lang('fr_FR')
        cls.env = cls.env(context=dict(cls.env.context, lang='fr_FR'))
        cls.company = cls.env.company
        cls.user = cls.env['res.users'].create({
            'name': 'Report Employee',
            'login': 'report_employee_mission_report@example.com',
            'email': 'report_employee_mission_report@example.com',
        })
        cls.manager = cls.env['res.users'].create({
            'name': 'Report Manager',
            'login': 'report_manager_mission_report@example.com',
            'email': 'report_manager_mission_report@example.com',
        })
        cls.employee = cls.env['hr.employee'].create({
            'name': 'Report Employee',
            'company_id': cls.company.id,
            'user_id': cls.user.id,
            'leave_manager_id': cls.manager.id,
        })
        cls.client_a = cls.env['res.partner'].create({'name': 'A Client'})
        cls.client_b = cls.env['res.partner'].create({'name': 'B Client'})
        cls.project_a = cls.env['project.project'].create({'name': 'Project A', 'partner_id': cls.client_a.id})
        cls.project_b = cls.env['project.project'].create({'name': 'Project B', 'partner_id': cls.client_b.id})
        for project in (cls.project_a, cls.project_b):
            cls.env['project.task'].create({
                'name': 'Task', 'project_id': project.id, 'user_ids': [(6, 0, cls.user.ids)]})
        cls.leave_type = cls.env['hr.work.entry.type'].create({
            'name': 'Report test time off',
            'code': 'RTT',
            'count_as': 'absence',
            'requires_allocation': False,
            'leave_validation_type': 'no_validation',
        })
        cls.env['mission.public.holiday.wizard'].create({
            'year': YEAR, 'company_id': cls.company.id})._generate()
        # May 2031: 1st, 8th and 22nd (Ascension) are public holidays, all
        # on Thursdays. 22 weekdays - 3 = 19 working days.
        cls._entry(cls.project_a, '2031-05-05', '2031-05-16')   # 9 days: 8 May is off
        cls._entry(cls.project_b, '2031-05-26', '2031-05-27')   # 2 days
        cls._entry(False, '2031-05-19', '2031-05-19')           # 1 day off
        cls.report = cls.env['mission.activity.report'].create({
            'employee_id': cls.employee.id, 'date_from': '2031-05-17'})

    @classmethod
    def _entry(cls, project, date_from, date_to):
        return cls.env['hr.leave'].create({
            'employee_id': cls.employee.id,
            'project_id': project.id if project else False,
            'work_entry_type_id': False if project else cls.leave_type.id,
            'request_date_from': date_from,
            'request_date_to': date_to,
        })

    def test_easter(self):
        self.assertEqual(easter_sunday(2024), date(2024, 3, 31))
        self.assertEqual(easter_sunday(2026), date(2026, 4, 5))
        self.assertEqual(easter_sunday(2031), date(2031, 4, 13))

    def test_public_holidays_generated_once(self):
        holidays = self.env['resource.calendar.leaves'].search([
            ('resource_id', '=', False), ('company_id', '=', self.company.id),
            ('date_from', '>=', '%s-01-01' % (YEAR - 1)), ('date_to', '<=', '%s-01-02' % (YEAR + 1))])
        self.assertEqual(len(holidays), 11)
        again = self.env['mission.public.holiday.wizard'].create({'year': YEAR})._generate()
        self.assertFalse(again)
        alsace = self.env['mission.public.holiday.wizard'].create(
            {'year': YEAR + 1, 'alsace_moselle': True})._generate()
        self.assertEqual(len(alsace), 13)

    def test_month_is_stored_as_first_day(self):
        self.assertEqual(self.report.date_from, date(YEAR, 5, 1))
        self.assertEqual(self.report.date_to, date(YEAR, 5, 31))

    def test_report_data(self):
        data = self.report._get_report_data()
        self.assertEqual(data['potential_days'], 19)
        self.assertEqual([line['project'] for line in data['missions']], ['Project A', 'Project B'])
        line_a = data['missions'][0]
        self.assertEqual(line_a['total'], 9)
        self.assertIsNone(line_a['values'][0], "1 May is a public holiday")
        self.assertIsNone(line_a['values'][2], "3 May is a Saturday")
        self.assertEqual(line_a['values'][4], 1, "5 May is a mission day")
        self.assertEqual(line_a['values'][1], 0, "2 May is a working day without mission")
        self.assertEqual(data['mission_total'], 11)
        self.assertEqual(data['absence_total'], 1)
        self.assertEqual(data['absences'][0]['label'], 'Report test time off')
        self.assertTrue(data['days'][0]['holiday'])
        self.assertTrue(data['days'][18]['absence'])
        self.assertEqual(data['totals'][18], 1)
        self.assertEqual(data['totals'][19], 0)
        self.assertEqual(self.report.mission_days, 11)

    def test_client_data_keeps_one_client(self):
        self.assertEqual(self.report._get_client_partner_ids(), [self.client_a.id, self.client_b.id])
        data = self.report._get_render_data(partner_id=self.client_b.id)
        self.assertEqual([line['project'] for line in data['missions']], ['Project B'])
        self.assertEqual(data['mission_total'], 2)
        self.assertEqual(data['partner'], 'B Client')

    def test_workflow(self):
        report = self.report.with_user(self.user)
        with self.assertRaises(UserError):
            report.write({'state': 'validated'})
        report.action_submit()
        self.assertEqual(report.state, 'submitted')
        self.assertTrue(report.submit_date)
        with self.assertRaises(AccessError):
            report.action_validate()
        self.report.with_user(self.manager).action_validate()
        self.assertEqual(self.report.state, 'validated')
        # A validated report keeps its figures.
        self._entry(self.project_a, '2031-05-28', '2031-05-28')
        self.assertEqual(self.report._get_report_data()['mission_total'], 11)
        self.report.with_user(self.manager).action_reset_to_draft()
        self.assertEqual(self.report.state, 'draft')
        self.assertEqual(self.report._get_report_data()['mission_total'], 12)

    def test_one_report_per_employee_and_month(self):
        with self.assertRaises(Exception), mute_logger('odoo.sql_db'), self.cr.savepoint():
            self.env['mission.activity.report'].create({
                'employee_id': self.employee.id, 'date_from': '2031-05-02'})

    def test_excel_export(self):
        import openpyxl
        template = self.env.ref('mission_report.activity_report_template_internal')
        template.action_generate_file()
        book = openpyxl.load_workbook(io.BytesIO(template._export(self.report)))
        sheet = book.worksheets[0]
        self.assertEqual(sheet['B3'].value, 'Report Employee')
        self.assertEqual(sheet['D8'].value, 1)
        # Missions: two lines from row 10; 5 May is column H.
        self.assertEqual(sheet['B10'].value, 'Project A')
        self.assertEqual(sheet['H10'].value, 1)
        self.assertEqual(sheet['B11'].value, 'Project B')
        # Time off: one line, pulled up to row 13; the total line follows.
        self.assertEqual(sheet['A13'].value, 'Report test time off')
        self.assertEqual(sheet['D14'].value, '=SUM(D10:D11)+SUM(D13:D13)')

    def test_client_excel_export_per_client(self):
        template = self.env.ref('mission_report.activity_report_template_client')
        template.action_generate_file()
        wizard = self.env['mission.activity.report.export'].create({
            'report_ids': [(6, 0, self.report.ids)], 'template_id': template.id})
        action = wizard.action_export()
        attachment = self.env['ir.attachment'].browse(int(action['url'].split('/')[3].split('?')[0]))
        self.assertEqual(attachment.mimetype, 'application/zip')

    def test_pdf_html(self):
        html, _kind = self.env['ir.actions.report']._render_qweb_html(
            'mission_report.action_report_activity_internal', self.report.ids)
        self.assertIn(b'Report Employee', html)
        self.assertIn(b'Report test time off', html)
        html, _kind = self.env['ir.actions.report']._render_qweb_html(
            'mission_report.action_report_activity_client', self.report.ids)
        self.assertNotIn(b'Report test time off', html)
        self.assertIn(b'B Client', html)

    def test_employee_downloads_own_reports(self):
        # An employee without any HR right prints and exports their own report.
        report = self.report.with_user(self.user)
        for xmlid in ('mission_report.action_report_activity_internal',
                      'mission_report.action_report_activity_client'):
            html, _kind = self.env['ir.actions.report'].with_user(self.user)._render_qweb_html(
                xmlid, report.ids)
            self.assertIn(b'Report Employee', html)
        template = self.env.ref('mission_report.activity_report_template_internal')
        template.action_generate_file()
        wizard = self.env['mission.activity.report.export'].with_user(self.user).create({
            'report_ids': [(6, 0, report.ids)], 'template_id': template.id})
        self.assertEqual(wizard.action_export()['type'], 'ir.actions.act_url')
        self.assertTrue(report.preview_html)

    def test_blank_workbook_in_french_with_print_area(self):
        import openpyxl
        self.env['res.lang']._activate_lang('fr_FR')
        template = self.env.ref('mission_report.activity_report_template_internal')
        template.with_context(lang='fr_FR').action_generate_file()
        self.assertTrue(template.file_generated)
        sheet = openpyxl.load_workbook(io.BytesIO(template._export(self.report))).worksheets[0]
        self.assertEqual(sheet['A3'].value, 'Employé :')
        self.assertTrue(sheet.print_area)
        # A workbook uploaded by the user is not remade by module updates.
        template.write({'file': template.file})
        self.assertFalse(template.file_generated)

    def test_preview_follows_the_form_before_saving(self):
        """L'aperçu suit le salarié et le mois choisis sans attendre l'enregistrement."""
        draft = self.env['mission.activity.report'].new({
            'employee_id': self.employee.id, 'date_from': date(YEAR, 5, 1)})
        self.assertIn('Project A', draft.preview_html)
        self.assertEqual(draft.potential_days, 19)
        draft.date_from = date(YEAR, 4, 1)
        self.assertNotIn('Project A', draft.preview_html or '')

    def test_day_notes_and_comment_reach_the_report(self):
        self.report.write({
            'comment': "Déplacement avancé d'une semaine.",
            'note_ids': [(0, 0, {'date': date(YEAR, 5, 6), 'note': "Audit client"})],
        })
        self.assertIn("Audit client", self.report.preview_html)
        self.assertIn("Déplacement avancé", self.report.preview_html)
        html, _kind = self.env['ir.actions.report']._render_qweb_html(
            'mission_report.action_report_activity_internal', self.report.ids)
        self.assertIn("Audit client".encode(), html)
        self.assertIn("Déplacement avancé".encode(), html)

    def test_a_note_outside_the_month_is_refused(self):
        with self.assertRaises(ValidationError):
            self.report.write({
                'note_ids': [(0, 0, {'date': date(YEAR, 6, 2), 'note': "Hors mois"})]})

    def test_excel_carries_the_notes_and_the_comment(self):
        import openpyxl
        self.report.write({
            'comment': "Semaine décalée à la demande du client.",
            'note_ids': [(0, 0, {'date': date(YEAR, 5, 6), 'note': "Audit"})],
        })
        template = self.env.ref('mission_report.activity_report_template_internal')
        template.action_generate_file()
        sheet = openpyxl.load_workbook(io.BytesIO(template._export(self.report))).worksheets[0]
        texts = [cell.value for row in sheet.iter_rows() for cell in row if isinstance(cell.value, str)]
        self.assertIn("Audit", texts)
        self.assertTrue(any("Semaine décalée" in text for text in texts), texts)
        self.assertIn("Informations", texts)

    def test_reminders_of_the_monthly_report(self):
        """The employee is asked for the report of the month gone, then the manager to validate it."""
        Report = self.env['mission.activity.report']
        kind = self.env.ref('mission_report.mail_activity_type_report')

        def tasks(user):
            return self.report.sudo().activity_ids.filtered(lambda a: a.activity_type_id == kind and a.user_id == user)
        self.company.mission_reminder_day = 0
        Report._cron_remind(date(YEAR, 6, 4))
        self.assertFalse(tasks(self.user), "no reminder day: no reminder")
        self.company.mission_reminder_day = 3
        Report._cron_remind(date(YEAR, 6, 2))
        self.assertFalse(tasks(self.user), "before the reminder day")
        Report._cron_remind(date(YEAR, 6, 4))
        Report._cron_remind(date(YEAR, 6, 5))
        self.assertEqual(len(tasks(self.user)), 1, "once, however many runs")
        self.assertIn("mai", tasks(self.user).summary.lower())
        self.report.with_user(self.user).action_submit()
        self.assertFalse(tasks(self.user), "submitting ends the reminder")
        Report._cron_remind(date(YEAR, 6, 6))
        self.assertFalse(tasks(self.user), "a submitted report is not asked for again")
        self.assertEqual(len(tasks(self.manager)), 1, "the manager is asked to validate it")
        self.report.with_user(self.manager).action_validate()
        self.assertFalse(tasks(self.manager))

    def test_days_without_entry_are_counted(self):
        """May 2031: 19 working days, 11 of mission, 1 off: 7 days nobody entered."""
        self.assertEqual(self.report.missing_days, 7)
        self._entry(self.project_a, '2031-05-02', '2031-05-02')
        self.report.invalidate_recordset()
        self.assertEqual(self.report.missing_days, 6)
