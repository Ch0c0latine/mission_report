# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Facturation à l'heure : saisie en heures, compte rendu, quantités livrées, volets, courriel."""
import io
import re
from datetime import date, datetime, timedelta

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase

from ..models.activity_report import INTERNAL, INTERNAL_KEY
from .test_independence import _migration

# Mai 2031 : 1er, 8 et 22 (Ascension) fériés, 19 jours ouvrés de 8 heures (calendrier de 40 heures).
YEAR = 2031


class TestHeures(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # These tests read the French documents of the module.
        cls.env['res.lang']._activate_lang('fr_FR')
        # A database may not have loaded French before: activating it does not load the translations.
        cls.env['ir.module.module']._load_module_terms(['mission_report'], ['fr_FR'])
        cls.env = cls.env(context=dict(cls.env.context, lang='fr_FR'))
        cls.company = cls.env.company
        cls.user = cls.env['res.users'].create({
            'name': 'Employé Heures', 'login': 'heures_employee_mission_report@example.com',
            'email': 'heures_employee_mission_report@example.com'})
        manager = cls.env['res.users'].create({
            'name': 'Responsable Heures', 'login': 'heures_manager_mission_report@example.com',
            'email': 'heures_manager_mission_report@example.com'})
        cls.employee = cls.env['hr.employee'].create({
            'name': 'Employé Heures', 'company_id': cls.company.id,
            'user_id': cls.user.id, 'leave_manager_id': manager.id})
        # Le calendrier standard d'Odoo 20 compte des durées (8 h autour de midi) : ces tests lisent des
        # heures précises, le salarié a donc un calendrier à plages horaires, 8 h-12 h et 13 h-17 h.
        cls.employee.resource_calendar_id = cls.env['resource.calendar'].create({
            'name': 'Quarante heures à plages', 'attendance_ids': [
                Command.create({'dayofweek': str(day), 'hour_from': 8.0, 'hour_to': 12.0}) for day in range(5)] + [
                Command.create({'dayofweek': str(day), 'hour_from': 13.0, 'hour_to': 17.0}) for day in range(5)]})
        cls.client_h = cls.env['res.partner'].create({'name': 'Client Heures'})
        cls.client_d = cls.env['res.partner'].create({'name': 'Client Jours'})
        cls.project_h = cls._project('Mission H', cls.client_h)
        cls.project_h2 = cls._project('Mission H2', cls.client_h)
        cls.project_d = cls._project('Mission D', cls.client_d)
        cls.env['mission.public.holiday.wizard'].create({'year': YEAR, 'company_id': cls.company.id})._generate()
        cls.hour = cls.env.ref('uom.product_uom_hour')
        cls.service = cls.env['product.product'].create({
            'name': 'Assistance', 'type': 'service', 'list_price': 600.0, 'invoice_policy': 'delivery'})
        cls.order_h = cls._order(cls.project_h, 'hour', [(150.0, 80.0, cls.hour)])
        cls.order_h2 = cls._order(cls.project_h2, 'hour', [(50.0, 90.0, cls.hour)])
        cls.order_d = cls._order(cls.project_d, 'day', [(40.0, 600.0, None)])

    @classmethod
    def _project(cls, name, partner):
        project = cls.env['project.project'].create({'name': name, 'partner_id': partner.id})
        cls.env['project.task'].create({'name': 'Tâche', 'project_id': project.id, 'user_ids': [(6, 0, cls.user.ids)]})
        return project

    @classmethod
    def _order(cls, project, unit, lines, confirm=True, **vals):
        """Une affaire de la mission : ``lines`` = [(quantité, prix, unité de mesure)]."""
        order = cls.env['sale.order'].create({
            'partner_id': project.partner_id.id, 'mission_billing_unit': unit,
            'order_line': [Command.create(dict({
                'product_id': cls.service.id, 'product_uom_qty': quantity, 'price_unit': price,
            }, **({'product_uom_id': uom.id} if uom else {}))) for quantity, price, uom in lines],
            **vals,
        })
        if confirm:
            order.action_confirm()
        order.project_id = project
        return order

    def _entry(self, project, date_from, date_to=None, env=None, **vals):
        return (env or self.env)['hr.leave'].create(dict({
            'employee_id': self.employee.id, 'project_id': project.id,
            'request_date_from': date_from, 'request_date_to': date_to or date_from}, **vals))

    def _report(self, month):
        return self.env['mission.activity.report'].create({'employee_id': self.employee.id, 'date_from': month})

    def _validate(self, report):
        report.action_submit()
        report.action_validate()

    def _index(self, day):
        return int(day[-2:]) - 1

    # -- Saisie -----------------------------------------------------------------

    def test_journee_entiere_en_heures(self):
        entry = self._entry(self.project_h, '2031-05-05')
        self.assertTrue(entry.mission_hourly)
        self.assertEqual(entry.mission_duration, 'day')
        self.assertFalse(entry.request_unit_hours)
        self.assertEqual(entry.number_of_hours, 8.0)
        self.assertEqual(entry.duration_display, "8:00 heures")
        self.assertEqual(entry._mission_hours_by_day(), {date(2031, 5, 5): 8.0})
        # Plusieurs jours : les heures de chacun, jour férié exclu.
        week = self._entry(self.project_h, '2031-05-12', '2031-05-14')
        self.assertEqual(week.number_of_hours, 24.0)
        self.assertEqual(sum(week._mission_hours_by_day().values()), 24.0)

    def test_demi_journee_compte_la_moitie(self):
        entry = self._entry(self.project_h, '2031-05-05', mission_duration='half',
                            request_date_from_period='am', request_date_to_period='am')
        self.assertTrue(entry.request_unit_half)
        self.assertEqual(entry.number_of_hours, 4.0)
        self.assertEqual(entry._mission_hours_by_day(), {date(2031, 5, 5): 4.0})
        # La moitié des heures du jour, même quand le matin et l'après-midi ne sont pas égaux.
        calendar = self.env['resource.calendar'].create({
            'name': 'Sept heures', 'attendance_ids': [
                Command.create({'dayofweek': str(day), 'hour_from': 8.0,
                                'hour_to': 12.0, 'day_period': 'morning'}) for day in range(5)] + [
                Command.create({'dayofweek': str(day), 'hour_from': 13.0,
                                'hour_to': 16.0, 'day_period': 'afternoon'}) for day in range(5)]})
        self.employee.resource_calendar_id = calendar
        afternoon = self._entry(self.project_h, '2031-05-06', mission_duration='half',
                                request_date_from_period='pm', request_date_to_period='pm')
        self.assertEqual(afternoon.number_of_hours, 3.5)
        self.assertEqual(afternoon._mission_hours_by_day(), {date(2031, 5, 6): 3.5})

    def test_heures_personnalisees(self):
        entry = self._entry(self.project_h, '2031-05-05', mission_duration='hours',
                            request_hour_from=9.0, request_hour_to=11.5)
        self.assertTrue(entry.request_unit_hours)
        self.assertEqual(entry.number_of_hours, 2.5)
        self.assertEqual(entry.duration_display, "2:30 heures")
        self.assertEqual(entry._mission_hours_by_day(), {date(2031, 5, 5): 2.5})

    def test_heures_hors_horaires_de_travail(self):
        """Par défaut seules comptent les heures de l'horaire ; la société peut les compter toutes."""
        evening = dict(mission_duration='hours', request_hour_from=18.0, request_hour_to=21.0)
        early = self._entry(self.project_h, '2031-05-05', **dict(evening, request_hour_from=6.0, request_hour_to=9.0))
        self.assertEqual(early.number_of_hours, 1.0, "de 8 h à 9 h seulement, l'horaire commence à 8 h")
        self.company.mission_hours_outside_schedule = True
        late = self._entry(self.project_h, '2031-05-06', **evening)
        self.assertEqual(late.number_of_hours, 3.0)
        self.assertEqual(late._mission_hours_by_day(), {date(2031, 5, 6): 3.0})
        # Les journées entières et les demi-journées restent celles de l'horaire.
        self.assertEqual(self._entry(self.project_h, '2031-05-07').number_of_hours, 8.0)

    def test_deux_missions_le_meme_jour(self):
        self._entry(self.project_h, '2031-05-05', mission_duration='hours', request_hour_from=8.0, request_hour_to=12.0)
        self._entry(self.project_h2, '2031-05-05', mission_duration='hours', request_hour_from=13.0, request_hour_to=17.0)
        # Des plages qui se chevauchent sont refusées, comme pour toute saisie.
        with self.assertRaises(ValidationError):
            self._entry(self.project_h2, '2031-05-05', mission_duration='hours',
                        request_hour_from=11.0, request_hour_to=14.0)
        lines = self._report('2031-05-01')._get_report_data()['missions']
        self.assertEqual([(line['project'], line['unit'], line['total']) for line in lines],
                         [('Mission H', 'hour', 4.0), ('Mission H2', 'hour', 4.0)])

    def test_formulaire_de_saisie(self):
        """Le formulaire d'une mission à l'heure propose la durée en heures ; une mission au jour, non."""
        form = Form(self.env['hr.leave'].with_user(self.user).with_context(
            default_employee_id=self.employee.id, default_request_date_from='2031-05-05',
            default_request_date_to='2031-05-05'), view='hr_holidays.hr_leave_view_form')
        form.project_id = self.project_h
        self.assertTrue(form.mission_hourly)
        self.assertEqual(form.duration_display, "8:00 heures")
        form.mission_duration = 'hours'
        self.assertTrue(form.request_unit_hours)
        # Odoo 20 saisit les heures par une plage de dates avec heures (request_hour_from/to sont cachés).
        form.request_date_hour_from = datetime(2031, 5, 5, 14, 0)
        form.request_date_hour_to = datetime(2031, 5, 5, 16, 0)
        self.assertEqual(form.duration_display, "2:00 heures")
        entry = form.save()
        self.assertEqual((entry.mission_duration, entry.number_of_hours), ('hours', 2.0))
        form = Form(self.env['hr.leave'].with_context(
            default_employee_id=self.employee.id, default_request_date_from='2031-05-06',
            default_request_date_to='2031-05-06'), view='hr_holidays.hr_leave_view_form')
        form.project_id = self.project_h
        form.mission_duration = 'half'
        form.project_id = self.project_d
        self.assertFalse(form.mission_hourly)
        self.assertEqual(form.mission_duration, 'day')
        self.assertEqual(form.duration_display, "1 jour")

    def test_une_mission_au_jour_se_saisit_en_journees(self):
        with self.assertRaises(ValidationError):
            self._entry(self.project_d, '2031-05-05', mission_duration='half',
                        request_date_from_period='am', request_date_to_period='am')
        # Un créneau du calendrier en vue semaine, sur une mission au jour : une journée entière.
        entry = self._entry(self.project_d, '2031-05-06', request_unit_hours=True,
                            request_hour_from=9.0, request_hour_to=10.0)
        self.assertEqual((entry.mission_duration, entry.request_unit_hours), ('day', False))
        self.assertEqual(entry.number_of_days, 1.0)
        self.assertEqual(entry.duration_display, "1 jour")
        # Le même créneau sur une mission à l'heure : des heures.
        slot = self._entry(self.project_h, '2031-05-07', request_unit_hours=True,
                           request_hour_from=9.0, request_hour_to=10.0)
        self.assertEqual((slot.mission_duration, slot.number_of_hours), ('hours', 1.0))

    def test_une_affaire_au_jour_qui_accepte_les_demi_journees(self):
        self.order_d.mission_half_days = True
        half = self._entry(self.project_d, '2031-05-05', mission_duration='half',
                           request_date_from_period='am', request_date_to_period='am')
        self.assertEqual((half.number_of_days, half.number_of_hours), (0.5, 4.0))
        self.assertEqual(half.duration_display, "0,5 jour")
        self._entry(self.project_d, '2031-05-06')
        # Des heures restent réservées aux missions à l'heure.
        with self.assertRaises(ValidationError):
            self._entry(self.project_d, '2031-05-07', mission_duration='hours',
                        request_hour_from=9.0, request_hour_to=11.0)
        report = self._report('2031-05-01')
        self.assertEqual([(line['unit'], line['total']) for line in report._get_report_data()['missions']],
                         [('day', 1.5)])
        self._validate(report)
        self.assertEqual(self.order_d.order_line.qty_delivered, 1.5)

    def test_une_mission_sans_affaire_accepte_les_demi_journees(self):
        project = self._project('Mission interne', self.client_d)
        half = self._entry(project, '2031-05-05', mission_duration='half',
                           request_date_from_period='am', request_date_to_period='am')
        self.assertEqual(half.number_of_days, 0.5)
        self.assertTrue(half.mission_half_allowed)

    def test_une_affaire_sans_demi_journees_les_refuse_toujours(self):
        project = self._project('Mission avec affaire', self.client_d)
        order = self._order(project, 'day', [(10.0, 700.0, None)])
        with self.assertRaises(ValidationError):
            self._entry(project, '2031-05-05', mission_duration='half',
                        request_date_from_period='am', request_date_to_period='am')
        order.mission_half_days = True
        half = self._entry(project, '2031-05-06', mission_duration='half',
                           request_date_from_period='am', request_date_to_period='am')
        self.assertEqual(half.number_of_days, 0.5)

    def test_un_salarie_corrige_et_supprime_sa_saisie_libre(self):
        env = self.env(user=self.user)
        entry = self._entry(self.project_d, '2031-05-12', env=env)
        entry.write({'request_date_from': '2031-05-13', 'request_date_to': '2031-05-13'})
        self.assertEqual(str(entry.request_date_from), '2031-05-13')
        entry.unlink()
        self.assertFalse(entry.exists())

    def test_un_salarie_ne_touche_pas_la_saisie_d_un_autre(self):
        other_user = self.env['res.users'].create({
            'name': 'Autre salarié', 'login': 'heures_other_mission_report@example.com',
            'email': 'heures_other_mission_report@example.com'})
        self.env['hr.employee'].create({
            'name': 'Autre salarié', 'company_id': self.company.id, 'user_id': other_user.id})
        entry = self._entry(self.project_d, '2031-05-12')
        other = entry.with_user(other_user)
        with self.assertRaises(UserError):
            other.write({'request_date_from': '2031-05-13', 'request_date_to': '2031-05-13'})
        with self.assertRaises(UserError):
            other.unlink()
        self.assertTrue(entry.exists())

    def test_une_saisie_reprise_dans_un_compte_rendu_soumis_reste_figee(self):
        env = self.env(user=self.user)
        # Le lundi 2 juin 2031 est férié (Pentecôte) : on pointe le 3.
        entry = self._entry(self.project_d, '2031-06-03', env=env)
        self._report('2031-06-01').action_submit()
        with self.assertRaises(UserError) as caught:
            entry.unlink()
        self.assertIn("brouillon", str(caught.exception.args[0]))
        with self.assertRaises(UserError):
            entry.write({'request_date_from': '2031-06-04', 'request_date_to': '2031-06-04'})
        self.assertTrue(entry.exists())

    def test_une_demi_journee_au_tarif_propre(self):
        product = self.env['product.product'].create({
            'name': 'Demi-journée', 'type': 'service', 'list_price': 450.0, 'invoice_policy': 'delivery',
            'mission_half_day': True})
        project = self._project('Mission Demie', self.client_d)
        order = self._order(project, 'day', [(10.0, 700.0, None)], confirm=False, mission_half_days=True)
        order.order_line = [Command.create({'product_id': product.id, 'product_uom_qty': 0.0})]
        order.action_confirm()
        order.project_id = project
        self._entry(project, '2031-05-05')
        for day, period in (('2031-05-06', 'am'), ('2031-05-07', 'pm')):
            self._entry(project, day, mission_duration='half',
                        request_date_from_period=period, request_date_to_period=period)
        # Matin et après-midi d'un même jour : une journée entière.
        for period in ('am', 'pm'):
            self._entry(project, '2031-05-09', mission_duration='half',
                        request_date_from_period=period, request_date_to_period=period)
        report = self._report('2031-05-01')
        self._validate(report)
        day_line, half_line = order.order_line.sorted(lambda l: (l.sequence, l.id))
        self.assertEqual((day_line.qty_delivered, half_line.qty_delivered), (2.0, 2.0))
        self.assertEqual(order.order_line.filtered('mission_day_line'), order.order_line)
        self.assertEqual(self.env['mission.margin']._day_lines(order), day_line)

    def test_une_ligne_a_l_heure_sur_une_affaire_au_jour(self):
        """Assistance à distance facturée à l'heure : les journées ne vont pas sur sa ligne, qui s'affiche « 1 h »."""
        half = self.env['product.product'].create({
            'name': 'Demi-journée', 'type': 'service', 'list_price': 450.0, 'invoice_policy': 'delivery',
            'mission_half_day': True})
        hourly = self.env['product.product'].create({
            'name': 'Assistance à distance', 'type': 'service', 'list_price': 130.0, 'invoice_policy': 'delivery',
            'mission_hourly': True})
        project = self._project('Mission Heure', self.client_d)
        order = self._order(project, 'day', [(10.0, 700.0, None)], confirm=False, mission_half_days=True)
        order.order_line = [Command.create({'product_id': half.id, 'product_uom_qty': 1.0}),
                            Command.create({'product_id': hourly.id, 'product_uom_qty': 1.0})]
        order.action_confirm()
        order.project_id = project
        self._entry(project, '2031-05-05')
        self._entry(project, '2031-05-06', mission_duration='half',
                    request_date_from_period='am', request_date_to_period='am')
        self._validate(self._report('2031-05-01'))
        day_line, half_line, hour_line = order.order_line.sorted(lambda l: (l.sequence, l.id))
        self.assertFalse(hour_line.mission_day_line, "the hourly line is not a days line")
        self.assertEqual(hour_line.qty_delivered, 0.0, "no day goes to the hourly line")
        self.assertEqual((day_line.qty_delivered, half_line.qty_delivered), (1.0, 1.0))
        self.assertFalse(order.mission_unit_warning)
        self.assertRegex(day_line.mission_quantity_label(), r"^10 \w+$")
        self.assertEqual(half_line.mission_quantity_label(), "1", "the quantity alone for a half day")
        self.assertEqual(hour_line.mission_quantity_label(), "1 h")
        hour_line.qty_delivered = 3.0  # hours entered by hand
        self.assertEqual(hour_line.qty_delivered, 3.0)

    def test_une_ligne_au_forfait_garde_sa_quantite(self):
        """Cahier au forfait : les journées ne vont pas sur sa ligne, qui s'affiche « Forfait »."""
        flat = self.env['product.product'].create({
            'name': 'Cahier de soudage', 'type': 'service', 'list_price': 2400.0, 'invoice_policy': 'delivery',
            'mission_flat_fee': True})
        project = self._project('Mission Forfait', self.client_d)
        order = self._order(project, 'day', [(5.0, 700.0, None)], confirm=False)
        order.order_line = [Command.create({'product_id': flat.id, 'product_uom_qty': 1.0})]
        order.action_confirm()
        order.project_id = project
        day_line, flat_line = order.order_line.sorted(lambda l: (l.sequence, l.id))
        self.assertFalse(flat_line.mission_day_line, "a flat fee line is not a days line")
        self.assertTrue(day_line.mission_day_line)
        self._entry(project, '2031-05-05', '2031-05-07')
        self._validate(self._report('2031-05-01'))
        self.assertEqual((day_line.qty_delivered, flat_line.qty_delivered), (3.0, 0.0))
        self.env['mission.activity.report']._sale_sync_delivered([project.id])
        self.assertEqual(flat_line.qty_delivered, 0.0, "the synchronisation never touches it")
        self.assertEqual(flat_line.with_context(lang='fr_FR').mission_quantity_label(), "Forfait")
        flat_line.product_uom_qty = 2.0
        self.assertEqual(flat_line.with_context(lang='fr_FR').mission_quantity_label(), "2 forfaits")
        flat.mission_flat_fee = False
        self.assertTrue(flat_line.mission_day_line, "the flag is read at once")

    def _hourly_product(self, **vals):
        return self.env['product.product'].create(dict({
            'name': 'Assistance à distance', 'type': 'service', 'list_price': 130.0, 'invoice_policy': 'delivery',
            'mission_hourly': True}, **vals))

    def test_ligne_a_l_heure_cas_limites(self):
        hourly = self._hourly_product()
        project = self._project('Mission Heure 2', self.client_d)
        order = self._order(project, 'day', [(5.0, 700.0, None)], confirm=False)
        order.order_line = [Command.create({'product_id': hourly.id, 'product_uom_qty': 2.0}),
                            Command.create({'display_type': 'line_note', 'name': 'Une note'})]
        order.action_confirm()
        order.project_id = project
        day_line, hour_line, note = order.order_line.sorted(lambda l: (l.sequence, l.id))
        # a note is no days line and no hourly line; an hourly line is not a days line
        self.assertEqual((day_line.mission_day_line, hour_line.mission_day_line, note.mission_day_line),
                         (True, False, False))
        # days entered, report validated: only the days line moves, the hourly line keeps its hand-made quantity
        hour_line.qty_delivered = 1.5
        self._entry(project, '2031-05-05', '2031-05-07')
        self._validate(self._report('2031-05-01'))
        self.assertEqual((day_line.qty_delivered, hour_line.qty_delivered), (3.0, 1.5))
        # validating again, or resetting the report, never touches the hourly line
        self.env['mission.activity.report']._sale_sync_delivered([project.id])
        self.assertEqual(hour_line.qty_delivered, 1.5)
        # the label: a mix of hourly and day lines falls back to a plain quantity, never "h"
        mixed = day_line | hour_line
        self.assertFalse(mixed.mission_quantity_label().endswith(" h"))
        # fractions and thousands
        hour_line.product_uom_qty = 2.5
        self.assertEqual(hour_line.mission_quantity_label(), "2,5 h")
        hour_line.product_uom_qty = 1500.0
        self.assertEqual(hour_line.mission_quantity_label(), "1 500 h")

    def test_ligne_a_l_heure_facturee_sur_la_quantite_livree(self):
        hourly = self._hourly_product()
        project = self._project('Mission Heure 3', self.client_d)
        order = self._order(project, 'day', [(5.0, 700.0, None)], confirm=False)
        order.order_line = [Command.create({'product_id': hourly.id, 'product_uom_qty': 4.0})]
        order.action_confirm()
        order.project_id = project
        hour_line = order.order_line.filtered(lambda l: l.product_id == hourly)
        hour_line.qty_delivered = 3.0
        invoice = order._create_invoices()
        lines = invoice.invoice_line_ids
        self.assertEqual(lines.mapped('quantity'), [3.0], "only the hours delivered are invoiced")
        self.assertEqual(lines.product_id, hourly)

    def test_la_case_a_l_heure_change_le_calcul(self):
        product = self.env['product.product'].create({
            'name': 'Prestation mixte', 'type': 'service', 'list_price': 100.0, 'invoice_policy': 'delivery'})
        project = self._project('Mission Heure 4', self.client_d)
        order = self._order(project, 'day', [(5.0, 700.0, None)], confirm=False)
        order.order_line = [Command.create({'product_id': product.id, 'product_uom_qty': 1.0})]
        line = order.order_line.sorted(lambda l: (l.sequence, l.id))[-1]
        self.assertTrue(line.mission_day_line)
        product.mission_hourly = True
        self.assertFalse(line.mission_day_line, "the flag is read at once")
        product.mission_hourly = False
        self.assertTrue(line.mission_day_line)

    def test_ligne_a_l_heure_sur_une_affaire_a_l_heure(self):
        hourly = self._hourly_product()
        project = self._project('Mission Heure 5', self.client_d)
        order = self._order(project, 'hour', [(40.0, 80.0, self.hour)], confirm=False)
        order.order_line = [Command.create({'product_id': hourly.id, 'product_uom_qty': 2.0})]
        order.action_confirm()
        order.project_id = project
        main, apart = order.order_line.sorted(lambda l: (l.sequence, l.id))
        self.assertTrue(main.mission_day_line)
        self.assertFalse(apart.mission_day_line)
        self.assertFalse(order.mission_unit_warning)
        self.assertEqual(apart.mission_quantity_label(), "2 h")

    def test_formulaire_d_une_demi_journee_au_jour(self):
        def new_form(day):
            return Form(self.env['hr.leave'].with_context(
                default_employee_id=self.employee.id, default_request_date_from=day,
                default_request_date_to=day), view='hr_holidays.hr_leave_view_form')
        form = new_form('2031-05-05')
        form.project_id = self.project_d
        self.assertFalse(form.mission_half_allowed)
        self.order_d.mission_half_days = True
        form = new_form('2031-05-12')
        form.project_id = self.project_d
        self.assertTrue(form.mission_half_allowed)
        form.mission_half = True
        self.assertEqual(form.mission_duration, 'half')
        entry = form.save()
        self.assertEqual((entry.mission_duration, entry.number_of_days), ('half', 0.5))

    def _half_day_form(self, day, env=None):
        return Form((env or self.env)['hr.leave'].with_context(
            default_employee_id=self.employee.id, default_request_date_from=day,
            default_request_date_to=day), view='hr_holidays.hr_leave_view_form')

    def test_formulaire_demi_journee_le_selecteur_se_choisit_avant_l_enregistrement(self):
        """Case Demi-journée puis Après-midi, sans enregistrer entre les deux : créneau de l'après-midi."""
        self.order_d.mission_half_days = True
        arch = self.env['hr.leave'].get_view(self.env.ref('hr_holidays.hr_leave_view_form').id)['arch']
        node = re.search(r'<field name="mission_half"[^>]*>', arch).group(0)
        self.assertIn("autosave", node, "the toggle must not save the entry at the click")
        slots = {}
        for period in ('am', 'pm'):
            form = self._half_day_form('2031-05-1%s' % (2 if period == 'am' else 3))
            form.project_id = self.project_d
            self.assertFalse(form.request_unit_half)
            form.mission_half = True
            self.assertTrue(form.request_unit_half, "the half day opens the day period")
            form.request_date_from_period = period  # editable: not saved yet
            entry = form.save()
            self.assertEqual((entry.request_date_from_period, entry.request_date_to_period), (period, period))
            self.assertEqual(entry.number_of_days, 0.5)
            self.assertEqual(entry.date_to - entry.date_from, timedelta(hours=4),
                             "half a day of the calendar, not the whole day")
            slots[period] = entry
        self.assertGreaterEqual(slots['pm'].date_from.hour, slots['am'].date_to.hour,
                                "the afternoon starts after the morning ends")

    def test_formulaire_demi_journee_avec_une_seule_societe_active(self):
        """Missions d'une société qui n'est pas active : jamais lues, donc pas d'erreur d'accès."""
        other = self.env['res.company'].create({'name': 'Autre société Heures'})
        foreign = self.env['project.project'].create({'name': 'Mission autre société', 'company_id': other.id})
        self.env['project.task'].create({
            'name': 'Tâche', 'project_id': foreign.id, 'user_ids': [(6, 0, self.user.ids)]})
        env = self.env(user=self.user, context=dict(self.env.context, allowed_company_ids=[self.company.id]))
        leave = env['hr.leave'].new({'employee_id': self.employee.id})
        names = leave.available_project_ids.mapped('display_name')  # raised an AccessError before
        self.assertIn('Mission D', names)
        self.assertNotIn('Mission autre société', names)
        self.order_d.mission_half_days = True
        form = self._half_day_form('2031-05-14', env=env)
        form.project_id = self.project_d
        form.request_date_from = date(2031, 5, 15)
        form.request_date_to = date(2031, 5, 15)
        form.mission_half = True
        self.assertEqual(form.save().number_of_days, 0.5)

    def test_la_mission_par_defaut_suit_l_ordre_des_taches(self):
        """La première mission proposée est celle de la première tâche, pas la première par nom."""
        first = self.env['project.project'].create({'name': 'ZZ Mission interne', 'partner_id': self.client_d.id})
        self.env['project.task'].create({
            'name': 'Première', 'sequence': -100, 'project_id': first.id, 'user_ids': [(6, 0, self.user.ids)]})
        leave = self.env['hr.leave'].new({'employee_id': self.employee.id})
        tasks = self.env['project.task'].sudo().search([('user_ids', 'in', self.user.id)])
        self.assertEqual(leave.available_project_ids.ids, tasks.project_id.ids)
        self.assertEqual(leave.available_project_ids.ids[:1], first.ids)

    def test_mission_par_defaut_avec_une_seule_societe_active(self):
        """Une seule société active : la mission par défaut est la première tâche de la société active,
        comme avant, sans celle d'une autre société même si sa tâche passe en premier."""
        other = self.env['res.company'].create({'name': 'Autre société Défaut'})
        foreign = self.env['project.project'].create({'name': 'AA Mission autre société', 'company_id': other.id})
        self.env['project.task'].create({
            'name': 'Tâche étrangère', 'sequence': -200, 'project_id': foreign.id,
            'user_ids': [(6, 0, self.user.ids)]})
        first = self.env['project.project'].create({'name': 'ZZ Mission par défaut', 'partner_id': self.client_d.id})
        self.env['project.task'].create({
            'name': 'Première', 'sequence': -100, 'project_id': first.id, 'user_ids': [(6, 0, self.user.ids)]})
        env = self.env(user=self.user, context=dict(self.env.context, allowed_company_ids=[self.company.id]))
        defaults = env['hr.leave'].default_get(['project_id'])
        self.assertEqual(defaults['project_id'], first.id)

    def test_un_salarie_sans_droit_rh_pointe_en_heures(self):
        self.assertFalse(self.user.has_group('hr_holidays.group_hr_holidays_user'))
        self.assertFalse(self.user.has_group('sales_team.group_sale_salesman'))
        env = self.env(user=self.user)
        defaults = env['hr.leave'].with_context(default_project_id=self.project_h.id).default_get(
            ['mission_duration', 'project_id'])
        self.assertEqual(defaults['mission_duration'], 'day')
        entry = self._entry(self.project_h, '2031-05-20', env=env, mission_duration='hours',
                            request_hour_from=9.0, request_hour_to=12.0)
        self.assertTrue(entry.mission_hourly)
        self.assertEqual(entry.number_of_hours, 3.0)
        report = env['mission.activity.report'].create({'employee_id': self.employee.id, 'date_from': '2031-05-01'})
        self.assertEqual(report.mission_hours, 3.0)
        with self.assertRaises(ValidationError):
            self._entry(self.project_d, '2031-05-21', env=env, mission_duration='hours',
                        request_hour_from=9.0, request_hour_to=12.0)

    # -- Compte rendu -------------------------------------------------------------

    def test_compte_rendu_unite_par_ligne_et_totaux_separes(self):
        self._entry(self.project_h, '2031-05-05', '2031-05-07')
        self._entry(self.project_h, '2031-05-09', mission_duration='hours', request_hour_from=9.0, request_hour_to=11.5)
        self._entry(self.project_d, '2031-05-12', '2031-05-13')
        report = self._report('2031-05-01')
        data = report._get_report_data()
        self.assertEqual([(line['project'], line['unit'], line['total']) for line in data['missions']],
                         [('Mission H', 'hour', 26.5), ('Mission D', 'day', 2.0)])
        self.assertEqual(data['potential_days'], 19.0)
        self.assertEqual(data['potential_hours'], 152.0)
        self.assertEqual(data['mission_total'], 2.0, "days only")
        self.assertEqual(data['mission_hours_total'], 26.5)
        self.assertEqual(data['missions'][0]['values'][self._index('2031-05-05')], 8.0)
        self.assertEqual(data['missions'][0]['values'][self._index('2031-05-09')], 2.5)
        self.assertEqual(data['mission_hour_totals'][self._index('2031-05-09')], 2.5)
        self.assertEqual(data['mission_totals'][self._index('2031-05-12')], 1.0)
        self.assertEqual(data['mission_totals'][self._index('2031-05-05')], 0.0, "no hours among the days")
        self.assertEqual(data['totals'][self._index('2031-05-05')], 0.0)
        self.assertIsNone(data['mission_hour_totals'][self._index('2031-05-08')], "public holiday")
        self.assertEqual((report.mission_days, report.mission_hours, report.potential_hours), (2.0, 26.5, 152.0))
        # Une IGD : un jour de présence est un jour qui porte une durée, en heures comme en jours.
        self.assertEqual(len(report._igd_presence_days(data, self.project_h)), 4)

    def test_une_mission_qui_change_d_unite_dans_le_mois(self):
        project = self._project('Mission S', self.client_d)
        first = self._order(project, 'day', [(10.0, 600.0, None)])
        first.write({'mission_date_start': '2031-06-01', 'mission_date_end': '2031-06-15'})
        second = self._order(project, 'hour', [(80.0, 75.0, self.hour)],
                             mission_date_start='2031-06-16', mission_date_end='2031-07-31')
        self._entry(project, '2031-06-11', '2031-06-18')
        june = self._report('2031-06-01')
        lines = june._get_report_data()['missions']
        self.assertEqual([(line['unit'], line['total']) for line in lines], [('day', 3.0), ('hour', 24.0)])
        self._validate(june)
        self.assertEqual(first.order_line.qty_delivered, 3.0)
        self.assertEqual(second.order_line.qty_delivered, 24.0)

    def test_un_compte_rendu_valide_avant_les_heures_se_lit_en_jours(self):
        self._entry(self.project_d, '2031-05-12', '2031-05-13')
        report = self._report('2031-05-01')
        self._validate(report)
        old = dict(report.snapshot)
        for key in ('mission_hours_total', 'mission_hour_totals', 'potential_hours'):
            old.pop(key)
        old['missions'] = [{k: v for k, v in line.items() if k != 'unit'} for line in old['missions']]
        report.with_context(**{INTERNAL_KEY: INTERNAL}).write({'snapshot': old})
        data = report._get_report_data()
        self.assertEqual([line['unit'] for line in data['missions']], ['day'])
        self.assertEqual((data['mission_total'], data['mission_hours_total']), (2.0, 0.0))
        self.assertIsNone(data['potential_hours'])
        self.assertNotIn('unit', report.snapshot['missions'][0], "the snapshot itself is left as it is")
        html, _kind = self.env['ir.actions.report']._render_qweb_html(
            'mission_report.action_report_activity_internal', report.ids)
        self.assertNotIn('Heures ouvrées'.encode(), html)
        # Ses jours restent livrés en jours.
        self.env['mission.activity.report']._sale_sync_delivered()
        self.assertEqual(self.order_d.order_line.qty_delivered, 2.0)

    def test_pdf_et_excel(self):
        import openpyxl
        self._entry(self.project_h, '2031-05-05')
        self._entry(self.project_d, '2031-05-12')
        report = self._report('2031-05-01')
        Report = self.env['ir.actions.report']
        html, _kind = Report._render_qweb_html('mission_report.action_report_activity_internal', report.ids)
        for text in ('Heures ouvrées', 'Unité', '<td>heures</td>', '<td>jours</td>', '<span>152</span>'):
            self.assertIn(text.encode(), html)
        # Rapport client : la page du client à l'heure dit les heures, celle du client au jour reste comme avant.
        html, _kind = Report._render_qweb_html('mission_report.action_report_activity_client', report.ids)
        self.assertEqual(html.count('Heures ouvrées'.encode()), 1)
        self.assertIn(b'<td>heures</td>', html)
        self.assertNotIn(b'<td>jours</td>', html)
        template = self.env.ref('mission_report.activity_report_template_internal')
        template.action_generate_file()
        sheet = openpyxl.load_workbook(io.BytesIO(template._export(report))).worksheets[0]
        # Jours : la mission au jour, puis la ligne de congés vide ; leur total ne prend pas les heures.
        self.assertEqual(sheet['B10'].value, 'Mission D')
        self.assertEqual(sheet['A13'].value, 'Total (jours)')
        self.assertEqual(sheet['D13'].value, '=SUM(D10:D10)+SUM(D12:D12)')
        # Heures : sous le total des jours, avec leur propre total.
        self.assertIn('152', sheet['A14'].value)
        self.assertEqual(sheet['B15'].value, 'Mission H')
        self.assertEqual(sheet['H15'].value, 8.0)
        self.assertEqual(sheet['A16'].value, 'Total (heures)')
        self.assertEqual(sheet['H16'].value, '=SUM(H15:H15)')
        self.assertEqual(sheet['C16'].value, '=SUM(C15:C15)')
        cells = {cell.value: cell for cell in template.cell_ids}
        self.assertTrue(cells)
        self.assertEqual(template._line_value(report._get_report_data()['missions'][0], 'unit'), 'heures')
        self.assertEqual(template._header_value(report, report._get_render_data(), 'potential_hours'), 152.0)

    # -- Quantités livrées --------------------------------------------------------

    def test_heures_livrees_sur_les_lignes_mensuelles(self):
        project = self._project('Mission M', self.client_h)
        order = self.env['sale.order'].create({
            'partner_id': self.client_h.id, 'mission_billing_unit': 'hour',
            'order_line': [Command.create({
                'product_id': self.service.id, 'product_uom_id': self.hour.id, 'product_uom_qty': 100.0,
                'price_unit': 80.0, 'mission_period_start': first, 'mission_period_end': last,
            }) for first, last in (('2031-05-01', '2031-05-31'), ('2031-06-01', '2031-06-30'))]})
        order.action_confirm()
        order.project_id = project
        self._entry(project, '2031-05-12', '2031-05-13')
        self._entry(project, '2031-06-03', mission_duration='hours', request_hour_from=9.0, request_hour_to=12.0)
        self._validate(self._report('2031-05-01'))
        self._validate(self._report('2031-06-01'))
        self.assertEqual(order.order_line.mapped('qty_delivered'), [16.0, 3.0])

    def test_heures_livrees_au_prorata(self):
        self.order_h.order_line = [Command.create({
            'product_id': self.service.id, 'product_uom_id': self.hour.id, 'product_uom_qty': 50.0,
            'price_unit': 80.0})]
        self._entry(self.project_h, '2031-05-05', '2031-05-07')
        report = self._report('2031-05-01')
        self._validate(report)
        self.assertEqual(self.order_h.order_line.mapped('qty_delivered'), [18.0, 6.0])
        report.action_reset_to_draft()
        self.assertEqual(self.order_h.order_line.mapped('qty_delivered'), [0.0, 0.0])

    # -- Volets -------------------------------------------------------------------

    def _wizard(self, order, start, end, **vals):
        wizard = self.env['mission.volet.wizard'].with_context(default_order_id=order.id).create({})
        wizard.write(dict({'date_start': start, 'date_end': end}, **vals))
        return wizard

    def test_nouveau_volet_en_heures(self):
        self.order_h.write({'mission_date_start': '2031-01-01', 'mission_date_end': '2031-05-31'})
        wizard = self._wizard(self.order_h, '2031-06-01', '2031-06-30')
        self.assertEqual(wizard.mission_billing_unit, 'hour')
        self.assertFalse(wizard.unit_warning)
        # Juin 2031 : 21 jours de semaine, le lundi de Pentecôte (2 juin) chômé, 20 jours de 8 heures.
        self.assertEqual(wizard.days, 160.0)
        self.assertIn("Heures", wizard.plan)
        new = self.env['sale.order'].browse(wizard.action_create()['res_id'])
        line = new._volet_day_lines()
        self.assertEqual(new.mission_billing_unit, 'hour')
        self.assertEqual((line.product_uom_qty, line.product_uom_id, line.price_unit), (160.0, self.hour, 80.0))
        self.assertFalse(new.mission_unit_warning)
        self.assertEqual(line.mission_quantity_label(), "160 heures")

    def test_une_mission_passe_du_jour_a_l_heure_entre_deux_volets(self):
        self.order_d.write({'mission_date_start': '2031-05-01', 'mission_date_end': '2031-05-31'})
        wizard = self._wizard(self.order_d, '2031-06-01', '2031-06-30', mission_billing_unit='hour')
        self.assertTrue(wizard.unit_warning)
        new = self.env['sale.order'].browse(wizard.action_create()['res_id'])
        line = new._volet_day_lines()
        self.assertEqual(new.mission_billing_unit, 'hour')
        # L'unité et le prix de l'affaire d'origine : à revoir, l'affaire le signale sans bloquer.
        self.assertEqual((line.product_uom_qty, line.price_unit), (160.0, 600.0))
        self.assertTrue(new.mission_unit_warning)
        line.write({'product_uom_id': self.hour.id, 'price_unit': 75.0})
        self.assertFalse(new.mission_unit_warning)
        new.action_confirm()
        self._entry(self.project_d, '2031-05-12', '2031-05-13')
        self._entry(self.project_d, '2031-06-03')
        self._validate(self._report('2031-05-01'))
        june = self._report('2031-06-01')
        self.assertEqual([line['unit'] for line in june._get_report_data()['missions']], ['hour'])
        self._validate(june)
        self.assertEqual(self.order_d.order_line.qty_delivered, 2.0)
        self.assertEqual(line.qty_delivered, 8.0)

    # -- Documents ----------------------------------------------------------------

    def test_libelles_du_devis(self):
        line_h, line_d = self.order_h.order_line, self.order_d.order_line
        self.assertEqual(line_h.mission_quantity_label(), "150 heures")
        self.assertEqual(line_d.mission_quantity_label(), "40 jours")
        line_h.product_uom_qty = 1.0
        self.assertEqual(line_h.mission_quantity_label(), "1 heure")
        self.assertEqual((self.order_h.mission_unit_label(), self.order_h.mission_unit_label(plural=True)),
                         ("heure", "heures"))
        self.assertEqual((self.order_d.mission_unit_label(), self.order_d.mission_unit_label(plural=True)),
                         ("jour", "jours"))
        self.assertEqual(self.order_h.mission_unit_phrase(), "par heure travaillée")
        self.assertEqual(self.order_d.mission_unit_phrase(), "par jour travaillé")

    def test_avertissement_sur_l_unite_des_lignes(self):
        self.assertFalse(self.order_h.mission_unit_warning)
        self.assertFalse(self.order_d.mission_unit_warning)
        self.order_d.mission_billing_unit = 'hour'
        self.assertIn('Assistance', self.order_d.mission_unit_warning)
        self.order_h.mission_billing_unit = 'day'
        self.assertTrue(self.order_h.mission_unit_warning)

    def test_facturation_par_defaut_de_la_societe(self):
        self.assertEqual(self.env['sale.order'].new({}).mission_billing_unit, 'day')
        settings = self.env['res.config.settings'].create({'mission_billing_unit_default': 'hour'})
        settings.execute()
        self.assertEqual(self.company.mission_billing_unit_default, 'hour')
        order = self.env['sale.order'].create({'partner_id': self.client_h.id})
        self.assertEqual(order.mission_billing_unit, 'hour')

    def test_courriel_de_facture_en_heures(self):
        self._entry(self.project_h, '2031-05-05', '2031-05-07')
        self._entry(self.project_h, '2031-05-09', mission_duration='hours', request_hour_from=9.0, request_hour_to=11.5)
        self._validate(self._report('2031-05-01'))
        invoice = self.order_h._create_invoices()
        invoice.invoice_date = '2031-06-02'
        self.assertEqual(invoice.mission_mail_days_text(),
                         ["26,5 heures sur 152 réalisées par Employé Heures."])
        self.assertEqual(invoice.mission_mail_days(), [], "no day line on this mission")

    # -- Migration ----------------------------------------------------------------

    def test_migration_affaires_au_jour(self):
        self.env.flush_all()
        # Comme avant la mise à jour : des colonnes vides.
        self.env.cr.execute("ALTER TABLE sale_order ALTER COLUMN mission_billing_unit DROP NOT NULL")
        self.env.cr.execute("ALTER TABLE res_company ALTER COLUMN mission_billing_unit_default DROP NOT NULL")
        self.env.cr.execute("UPDATE sale_order SET mission_billing_unit = NULL WHERE id = %s", (self.order_d.id,))
        self.env.cr.execute("UPDATE res_company SET mission_billing_unit_default = NULL WHERE id = %s",
                            (self.company.id,))
        _migration('19.0.2.3.0', 'pre-migrate.py').migrate(self.env.cr, '19.0.2.2.1')
        self.env.invalidate_all()
        self.assertEqual(self.order_d.mission_billing_unit, 'day')
        self.assertEqual(self.order_h.mission_billing_unit, 'hour', "an order already set keeps its unit")
        self.assertEqual(self.company.mission_billing_unit_default, 'day')

    def test_pre_init_hook_cree_les_colonnes(self):
        from odoo.addons.mission_report.hooks import pre_init_hook
        self.env.flush_all()
        self.env.cr.execute("ALTER TABLE sale_order DROP COLUMN mission_billing_unit")
        self.env.cr.execute("ALTER TABLE res_company DROP COLUMN mission_billing_unit_default")
        pre_init_hook(self.env)
        pre_init_hook(self.env)  # idempotent
        self.env.cr.execute("SELECT count(*) FROM res_company WHERE mission_billing_unit_default <> 'day'")
        self.assertEqual(self.env.cr.fetchone()[0], 0)
        self.env.cr.execute("SELECT count(*) FROM sale_order WHERE mission_billing_unit IS NULL")
        self.assertEqual(self.env.cr.fetchone()[0], 0)

    def test_migration_type_activite_existant(self):
        activity = self.env.ref('mission_report.hr_leave_type_activite')
        self.assertEqual(activity.request_unit, 'hour')
        self.env.flush_all()
        self.env.cr.execute("UPDATE hr_work_entry_type SET request_unit = 'day' WHERE id = %s", (activity.id,))
        self.env.invalidate_all()
        entry = self._entry(self.project_d, '2031-05-12', '2031-05-13')
        self.assertEqual(entry.work_entry_type_id, activity)
        self.env.flush_all()
        before = entry.read(['date_from', 'date_to', 'number_of_days', 'number_of_hours',
                             'duration_display', 'request_unit_hours', 'request_unit_half'])[0]
        _migration('19.0.2.3.0', 'post-migrate.py').migrate(self.env.cr, '19.0.2.2.1')
        self.env.invalidate_all()
        self.assertEqual(activity.request_unit, 'hour')
        self.assertEqual(entry.read(list(before) [1:])[0], before)
        # Recalculée, une journée de mission au jour reste une journée.
        entry._compute_duration()
        self.assertEqual((entry.number_of_days, entry.number_of_hours), (2.0, 16.0))
        report = self._report('2031-05-01')
        self.assertEqual([(line['unit'], line['total']) for line in report._get_report_data()['missions']],
                         [('day', 2.0)])

    def test_heures_un_samedi_comptees_et_facturees(self):
        """Des heures hors horaire, que la société compte, valent aussi un samedi : elles sont facturées."""
        self.company.mission_hours_outside_schedule = True
        self._entry(self.project_h, '2031-05-10', mission_duration='hours',
                    request_hour_from=9.0, request_hour_to=12.0)
        report = self._report('2031-05-01')
        lines = report._get_report_data()['missions']
        self.assertEqual([(line['project'], line['unit'], line['total']) for line in lines],
                         [('Mission H', 'hour', 3.0)], "the hours of Saturday appear in the report")
        self.assertEqual(lines[0]['values'][self._index('2031-05-10')], 3.0)
        self._validate(report)
        self.assertEqual(self.order_h.order_line.qty_delivered, 3.0, "and in the delivered quantity")
    def test_hourly_delivered_quantity_cannot_go_below_what_is_invoiced(self):
        """The hours typed are a running total: the hours of the month alone would invoice a negative quantity."""
        hourly = self._hourly_product()
        project = self._project('Mission Heure 6', self.client_d)
        order = self._order(project, 'day', [(5.0, 700.0, None)], confirm=False)
        order.order_line = [Command.create({'product_id': hourly.id, 'product_uom_qty': 10.0})]
        order.action_confirm()
        order.project_id = project
        hour_line = order.order_line.filtered(lambda l: l.product_id == hourly)
        hour_line.qty_delivered = 5.0
        order._create_invoices().action_post()
        self.assertEqual(hour_line.qty_invoiced, 5.0)
        with self.assertRaises(ValidationError):
            hour_line.qty_delivered = 3.0  # the hours of the month, not the total
        self.assertEqual(hour_line.qty_delivered, 5.0)
        hour_line.qty_delivered = 8.0  # the total: 3 more hours
        self.assertEqual(hour_line.qty_to_invoice, 3.0)
