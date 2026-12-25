# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from datetime import date

from freezegun import freeze_time

from odoo.tests.common import TransactionCase
from odoo.exceptions import ValidationError


class TestHrLeaveMissionReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # These tests read the French texts of the module.
        cls.env['res.lang']._activate_lang('fr_FR')
        # A database may not have loaded French before: activating it does not load the translations.
        cls.env['ir.module.module']._load_module_terms(['mission_report'], ['fr_FR'])
        cls.env = cls.env(context=dict(cls.env.context, lang='fr_FR'))
        cls.company = cls.env.user.company_id
        cls.user = cls.env['res.users'].create({
            'name': 'Test User',
            'login': 'test_user_mission_report@example.com',
            'email': 'test_user_mission_report@example.com',
        })
        cls.employee = cls.env['hr.employee'].create({
            'name': 'Test Employee',
            'company_id': cls.company.id,
            'user_id': cls.user.id,
        })
        cls.partner = cls.env['res.partner'].create({
            'name': 'Test Client',
        })
        cls.project = cls.env['project.project'].create({
            'name': 'Test Project',
            'partner_id': cls.partner.id,
        })
        cls.task = cls.env['project.task'].create({
            'name': 'Test Task',
            'project_id': cls.project.id,
            'user_ids': [(6, 0, [cls.user.id])],
        })
        cls.leave_type = cls.env['hr.leave.type'].create({
            'name': 'Test Leave Type',
            'requires_allocation': False,
        })

    def test_create_mission_without_holiday_status(self):
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'holiday_status_id': False,
            'request_date_from': '2026-08-26',
            'request_date_to': '2026-08-26',
        })
        self.assertTrue(leave.id)
        self.assertTrue(leave.holiday_status_id)
        self.assertEqual(leave.holiday_status_id.name, 'Activité')

    def test_mission_with_own_schedule_needs_no_french_time_off_type(self):
        """French company without a reference time off type, employee with a schedule of their own."""
        if 'l10n_fr_reference_leave_type' not in self.company._fields:
            self.skipTest("l10n_fr_hr_holidays is not installed")
        self.company.country_id = self.env.ref('base.fr')
        self.company.l10n_fr_reference_leave_type = False
        self.employee.resource_calendar_id = self.company.resource_calendar_id.copy()
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'request_date_from': '2026-08-26',
            'request_date_to': '2026-08-26',
        })
        self.assertEqual(leave.number_of_days, 1.0)

    def test_partner_id_follows_project(self):
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'holiday_status_id': False,
            'request_date_from': '2026-08-26',
            'request_date_to': '2026-08-26',
        })
        self.assertEqual(leave.partner_id, self.partner)

        # Changer de mission doit faire suivre le client. On ne bascule pas vers
        # un congé ici : cela changerait le type, donc les dates, ce qu'hr_holidays
        # interdit sur une saisie validée - et une mission l'est dès sa création.
        other_partner = self.env['res.partner'].create({'name': 'Other Client'})
        other_project = self.env['project.project'].create({
            'name': 'Other Project',
            'partner_id': other_partner.id,
        })
        self.env['project.task'].create({
            'name': 'Other Task',
            'project_id': other_project.id,
            'user_ids': [(6, 0, [self.user.id])],
        })
        leave.write({'project_id': other_project.id})
        self.assertEqual(leave.partner_id, other_partner)

    def test_entry_type_defaults_to_mission_for_new_record(self):
        leave = self.env['hr.leave'].new({})
        self.assertEqual(leave.entry_type, 'mission')

    def test_entry_type_reflects_existing_leave(self):
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': False,
            'holiday_status_id': self.leave_type.id,
            'request_date_from': '2026-08-26',
            'request_date_to': '2026-08-26',
        })
        self.assertEqual(leave.entry_type, 'leave')

    def test_entry_type_leave_chooses_no_type_without_days_left(self):
        leave = self.env['hr.leave'].new({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'holiday_status_id': False,
        })
        leave.entry_type = 'leave'
        leave._onchange_entry_type()
        self.assertFalse(leave.holiday_status_id)

    def test_entry_type_mission_defaults_to_first_available_project(self):
        leave = self.env['hr.leave'].new({
            'employee_id': self.employee.id,
            'project_id': False,
            'holiday_status_id': self.leave_type.id,
        })
        leave.entry_type = 'mission'
        leave._onchange_entry_type()
        self.assertEqual(leave.project_id, leave.available_project_ids[:1])
        self.assertEqual(leave.project_id._origin, self.project)

    def test_available_project_ids_limited_to_assigned_tasks(self):
        other_project = self.env['project.project'].create({'name': 'Unassigned Project'})
        leave = self.env['hr.leave'].new({'employee_id': self.employee.id})
        # available_project_ids porte des NewId sur un enregistrement virtuel :
        # _origin ramène les projets réels.
        self.assertIn(self.project, leave.available_project_ids._origin)
        self.assertNotIn(other_project, leave.available_project_ids._origin)

    def test_check_employee_assigned_to_project(self):
        other_project = self.env['project.project'].create({'name': 'Unassigned Project'})
        with self.assertRaises(ValidationError):
            self.env['hr.leave'].create({
                'employee_id': self.employee.id,
                'project_id': other_project.id,
                'holiday_status_id': False,
                'request_date_from': '2026-08-26',
                'request_date_to': '2026-08-26',
            })

    def test_default_get_forces_empty_holiday_status(self):
        defaults = self.env['hr.leave'].with_context(
            default_holiday_status_id=self.leave_type.id
        ).default_get(['holiday_status_id'])
        self.assertFalse(defaults.get('holiday_status_id'))

    def test_onchange_project_clears_holiday_status(self):
        leave = self.env['hr.leave'].new({
            'holiday_status_id': self.leave_type.id,
            'project_id': self.project.id,
        })
        leave._onchange_project_id()
        self.assertFalse(leave.holiday_status_id)

    def test_onchange_holiday_status_clears_project(self):
        leave = self.env['hr.leave'].new({
            'holiday_status_id': self.leave_type.id,
            'project_id': self.project.id,
        })
        leave._onchange_holiday_status_id()
        self.assertFalse(leave.project_id)

    def test_constrains_exclusivity(self):
        # Test both set with standard leave type -> should raise ValidationError
        with self.assertRaises(ValidationError):
            self.env['hr.leave'].create({
                'employee_id': self.employee.id,
                'project_id': self.project.id,
                'holiday_status_id': self.leave_type.id,
                'request_date_from': '2025-01-08',
                'request_date_to': '2025-01-08',
            })

        # Test only project_id set -> should pass without error
        leave_mission = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'holiday_status_id': False,
            'request_date_from': '2025-01-08',
            'request_date_to': '2025-01-08',
        })
        self.assertTrue(leave_mission.id)

        # Test only holiday_status_id set -> should pass without error.
        # Un autre jour que la mission ci-dessus : deux saisies qui se
        # chevauchent sont refusées par hr_holidays.
        leave_holiday = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': False,
            'holiday_status_id': self.leave_type.id,
            'request_date_from': '2025-01-09',
            'request_date_to': '2025-01-09',
        })
        self.assertTrue(leave_holiday.id)

    def test_mission_meeting_speaks_of_activite(self):
        # L'événement Calendrier est créé à la validation, immédiate pour une
        # mission : c'est lui qui affichait "<salarié> en congé".
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'holiday_status_id': False,
            'request_date_from': '2026-08-26',
            'request_date_to': '2026-08-26',
        })
        self.assertTrue(leave.meeting_id, "La saisie de mission doit créer un événement Calendrier.")
        self.assertIn('en activité', leave.meeting_id.name)
        self.assertNotIn('congé', leave.meeting_id.name)

    def test_leave_meeting_keeps_the_native_wording(self):
        leave_type = self.env['hr.leave.type'].create({
            'name': 'Congé de test sans validation',
            'requires_allocation': False,
            'leave_validation_type': 'no_validation',
        })
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': False,
            'holiday_status_id': leave_type.id,
            'request_date_from': '2026-08-27',
            'request_date_to': '2026-08-27',
        })
        self.assertTrue(leave.meeting_id)
        self.assertNotIn('activité', leave.meeting_id.name)

    def test_mission_resource_leave_speaks_of_activite(self):
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'holiday_status_id': False,
            'request_date_from': '2026-08-28',
            'request_date_to': '2026-08-28',
        })
        resource_leave = self.env['resource.calendar.leaves'].search([('holiday_id', '=', leave.id)])
        self.assertTrue(resource_leave)
        self.assertIn('activité', resource_leave.name)

    @freeze_time('2026-09-23 12:00:00')
    def test_presence_badge_says_activite_during_a_mission(self):
        # Mercredi, en pleine journée de travail : le badge de présence passe à
        # "En congé" chez hr_holidays dès qu'une saisie est en cours.
        self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'holiday_status_id': False,
            'request_date_from': '2026-09-23',
            'request_date_to': '2026-09-23',
        })
        self.employee.invalidate_recordset()
        self.assertTrue(self.employee.is_absent)
        self.assertEqual(self.employee.hr_icon_display, 'presence_holiday_activity')
        # Le badge annonce une fin d'activité, pas un retour de congé : c'est le
        # dernier jour de la saisie, pas le jour de reprise.
        self.assertEqual(self.employee.activity_date_to, date(2026, 9, 23))

    @freeze_time('2026-09-23 12:00:00')
    def test_presence_badge_unchanged_during_a_leave(self):
        leave_type = self.env['hr.leave.type'].create({
            'name': 'Congé de test sans validation',
            'requires_allocation': False,
            'leave_validation_type': 'no_validation',
        })
        self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': False,
            'holiday_status_id': leave_type.id,
            'request_date_from': '2026-09-23',
            'request_date_to': '2026-09-23',
        })
        self.employee.invalidate_recordset()
        self.assertTrue(self.employee.is_absent)
        self.assertNotEqual(self.employee.hr_icon_display, 'presence_holiday_activity')
        self.assertFalse(self.employee.activity_date_to)

    @freeze_time('2026-09-23 12:00:00')
    def test_mission_keeps_the_normal_discuss_status(self):
        # Discuss affichait un avion et "De retour le ..." pendant une mission.
        self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': self.project.id,
            'holiday_status_id': False,
            'request_date_from': '2026-09-23',
            'request_date_to': '2026-09-23',
        })
        self.env.invalidate_all()
        self.assertFalse(self.employee.leave_date_to)
        self.assertFalse(self.user.im_status.startswith('leave_'))
        self.assertFalse(self.user.partner_id.im_status.startswith('leave_'))
        # Le badge de présence, lui, signale toujours la mission.
        self.assertEqual(self.employee.hr_icon_display, 'presence_holiday_activity')

    @freeze_time('2026-09-23 12:00:00')
    def test_leave_keeps_the_on_leave_discuss_status(self):
        leave_type = self.env['hr.leave.type'].create({
            'name': 'Congé de test sans validation',
            'requires_allocation': False,
            'leave_validation_type': 'no_validation',
        })
        self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': False,
            'holiday_status_id': leave_type.id,
            'request_date_from': '2026-09-23',
            'request_date_to': '2026-09-23',
        })
        self.env.invalidate_all()
        self.assertTrue(self.employee.leave_date_to)
        self.assertTrue(self.user.im_status.startswith('leave_'))
        self.assertTrue(self.user.partner_id.im_status.startswith('leave_'))

    def test_renamed_actions_and_menus_in_french(self):
        # En français, la traduction d'hr_holidays l'emportait sur le nom
        # redéfini en XML : "Mes congés" restait affiché.
        self.env['res.lang']._activate_lang('fr_FR')
        self.env['hr.leave']._sync_renamed_records_translations()
        action = self.env.ref('hr_holidays.hr_leave_action_my').with_context(lang='fr_FR')
        self.assertEqual(action.name, 'Mes saisies')
        menu = self.env.ref('hr_holidays.menu_open_department_leave_approve').with_context(lang='fr_FR')
        self.assertEqual(menu.name, "Saisies de l'équipe")
        # Titre du filtre du calendrier de saisie : "Type de congés" restait affiché.
        field = self.env['ir.model.fields']._get('hr.leave', 'holiday_status_id').with_context(lang='fr_FR')
        self.assertEqual(field.field_description, 'Type de saisie')

    def test_mission_accepted_message_speaks_of_activite(self):
        # "Votre Activité planifié le 2026-09-28 08:00:00 a été accepté" :
        # accord écrit pour un nom de congé, et date brute.
        # Une saisie par langue, à des dates distinctes : deux saisies qui se
        # chevauchent sont refusées par hr_holidays.
        for lang, date_from, date_to in (
            ('en_US', '2026-09-28', '2026-09-29'),
            ('fr_FR', '2026-10-05', '2026-10-06'),
        ):
            self.env['res.lang']._activate_lang(lang)
            leave = self.env['hr.leave'].with_context(lang=lang).create({
                'employee_id': self.employee.id,
                'project_id': self.project.id,
                'holiday_status_id': False,
                'request_date_from': date_from,
                'request_date_to': date_to,
            })
            bodies = leave.message_ids.mapped(lambda message: str(message.body))
            recorded = 'a été enregistrée' if lang == 'fr_FR' else 'has been recorded'
            self.assertTrue(any(recorded in body for body in bodies), bodies)
            self.assertFalse(any('planned on' in body or 'planifié le' in body for body in bodies), bodies)

    def test_leave_accepted_message_keeps_the_native_wording(self):
        leave_type = self.env['hr.leave.type'].create({
            'name': 'Congé de test sans validation',
            'requires_allocation': False,
            'leave_validation_type': 'no_validation',
        })
        leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'project_id': False,
            'holiday_status_id': leave_type.id,
            'request_date_from': '2026-09-28',
            'request_date_to': '2026-09-28',
        })
        bodies = leave.message_ids.mapped(lambda message: str(message.body))
        self.assertFalse(any('a été enregistrée' in body for body in bodies), bodies)

    def test_employee_change_picks_the_first_mission_of_the_period(self):
        ended = self.env['project.project'].create({
            'name': 'A Ended Project', 'partner_id': self.partner.id, 'date': '2020-01-31'})
        self.env['project.task'].create({
            'name': 'Old task', 'project_id': ended.id, 'user_ids': [(6, 0, [self.user.id])]})
        leave = self.env['hr.leave'].new({
            'employee_id': self.employee.id, 'request_date_from': '2026-09-28',
            'request_date_to': '2026-09-28'})
        leave._onchange_employee_id_mission()
        self.assertEqual(leave.project_id._origin, self.project, "the ended mission is not offered")

    def test_employee_change_keeps_a_mission_of_the_employee(self):
        other = self.env['project.project'].create({'name': 'Another mission', 'partner_id': self.partner.id})
        self.env['project.task'].create({
            'name': 'Task 2', 'project_id': other.id, 'user_ids': [(6, 0, [self.user.id])]})
        leave = self.env['hr.leave'].new({
            'employee_id': self.employee.id, 'project_id': other.id,
            'request_date_from': '2026-09-28', 'request_date_to': '2026-09-28'})
        leave._onchange_employee_id_mission()
        self.assertEqual(leave.project_id._origin, other)

    def test_leave_created_by_code_gets_no_default_mission(self):
        # The user of the session has a mission: a leave made by code (group leave, import)
        # must not receive it as a default.
        leave = self.env['hr.leave'].with_user(self.user).create({
            'employee_id': self.employee.id,
            'holiday_status_id': self.leave_type.id,
            'request_date_from': '2026-11-09',
            'request_date_to': '2026-11-09',
        })
        self.assertFalse(leave.project_id)
        self.assertEqual(leave.holiday_status_id, self.leave_type)
