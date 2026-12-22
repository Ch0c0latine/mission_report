# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Plusieurs affaires pour une même mission, chacune sur sa période.

Une mission (projet) n'a qu'un seul projet par affaire, mais peut avoir
plusieurs affaires qui se succèdent (les « volets »). Chaque affaire porte des
dates de début et de fin (facultatives tant qu'elle est seule). Une mission qui
a plusieurs affaires exige des périodes renseignées qui ne se chevauchent pas :

* les journées validées et les frais refacturés vont sur l'affaire dont la
  période contient leur date (avant la première, sur la première ; après la
  dernière, sur la dernière) ;
* les intervenants de la mission apparaissent sur chaque affaire.

Les dates se lisent aussi dans le titre du volet de la note de l'affaire
(« Volet 2 : période du 01/10/2026 au 31/03/2027 ») quand elles ne sont pas
renseignées.
"""
import re
from datetime import date, datetime, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import format_date

from .activity_report import INTERNAL, INTERNAL_KEY

_SPACE = r'(?:&nbsp;|\s|\xa0)*'
# « Volet 2 : période du 01/10/2026 au 31/03/2027 », avec ou sans espaces insécables.
VOLET_HEADING = re.compile(
    r'Volet' + _SPACE + r'(\d+)' + _SPACE + r':' + _SPACE + r'période du' + _SPACE
    + r'(\d\d/\d\d/\d{4})' + _SPACE + r'au' + _SPACE + r'(\d\d/\d\d/\d{4})')
# « Ce volet concerne la période du 01/07/2026 au 30/09/2026 : … » quand il n'y a pas de titre.
VOLET_PLAN_PERIOD = re.compile(
    r'Ce volet concerne la période du' + _SPACE + r'(\d\d/\d\d/\d{4})' + _SPACE + r'au' + _SPACE
    + r'(\d\d/\d\d/\d{4})')


class ProjectProject(models.Model):
    _inherit = 'project.project'

    def _mission_entries_measures(self):
        """Mesures du récapitulatif : des heures pour une mission facturée à l'heure, des jours
        pour une mission au jour, les deux quand ses affaires diffèrent (ou n'existent pas)."""
        self.ensure_one()
        units = set(self._mission_all_orders().mapped('mission_billing_unit'))
        if units == {'hour'}:
            return ['number_of_hours']
        if units == {'day'} or not units:
            return ['number_of_days']
        return ['number_of_days', 'number_of_hours']

    def action_mission_entries(self):
        """Les pointages (saisies d'activité) de la mission, par salarié et par mois.

        Les saisies refusées ou annulées ne comptent pas ; celles en attente d'approbation, si.
        """
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Time entries"),
            'res_model': 'hr.leave',
            'view_mode': 'pivot,list',
            'views': [(False, 'pivot'), (False, 'list')],
            'search_view_id': [self.env.ref('mission_report.hr_leave_view_search_mission_report').id],
            'domain': [('project_id', '=', self.id), ('state', 'not in', ('refuse', 'cancel'))],
            'context': {
                'search_default_groupby_employee': 1,
                'pivot_measures': self._mission_entries_measures(),
                'from_embedded_action': True,
            },
        }

    def _mission_all_orders(self):
        """Toutes les affaires de la mission, de la plus ancienne à la plus récente."""
        self.ensure_one()
        project = self.sudo()
        orders = self.env['sale.order'].sudo().search([('project_id', '=', project.id)])
        for name in ('sale_order_id', 'reinvoiced_sale_order_id'):
            if name in project._fields and project[name]:
                orders |= project[name]
        orders |= self.env['sale.order.line'].sudo().search([('project_id', '=', project.id)]).order_id
        orders = orders.filtered(lambda o: o.state != 'cancel')
        return orders.sorted(lambda o: (
            o.mission_date_start or (o.date_order.date() if o.date_order else date.min), o.id))

    def _mission_order_on(self, day):
        """L'affaire confirmée de la mission à cette date.

        Hors de toute période : l'affaire antérieure la plus proche (un jour
        entre deux affaires va sur la précédente), la première avant elles.
        """
        self.ensure_one()
        return self._mission_pick_order(self._mission_all_orders().filtered(lambda o: o.state == 'sale'), day)

    def _mission_billing_unit_on(self, day):
        """Unité de facturation de la mission à cette date : 'day' ou 'hour'.

        Celle de l'affaire confirmée de la date, sinon celle d'un devis (une saisie peut
        précéder la confirmation) ; au jour sans affaire.
        """
        self.ensure_one()
        order = self._mission_order_on(day) or self._mission_pick_order(self._mission_all_orders(), day)
        return order.mission_billing_unit or 'day'

    def _mission_half_days_on(self, day):
        """La mission accepte-t-elle les demi-journées à cette date ?

        Une mission sans affaire (interne) les accepte : rien n'est facturé. Avec une affaire,
        facturée au jour, il faut que celle-ci les accepte.
        """
        self.ensure_one()
        order = self._mission_order_on(day) or self._mission_pick_order(self._mission_all_orders(), day)
        if not order:
            return True
        return order.mission_billing_unit != 'hour' and bool(order.mission_half_days)

    def _mission_pick_order(self, orders, day):
        """Parmi ces affaires, celle dont la période contient la date (voir _mission_order_on)."""
        if not orders:
            return self.env['sale.order']
        if len(orders) == 1 or not day:
            return orders[-1]
        for order in orders:
            if order._mission_covers(day):
                return order
        dated = orders.filtered('mission_date_start').sorted(lambda o: (o.mission_date_start, o.id))
        if not dated:
            return orders[-1]
        before = dated.filtered(lambda o: o.mission_date_start <= day)
        return before[-1] if before else dated[0]

    def _mission_current_order(self):
        """L'affaire en cours : celle d'aujourd'hui."""
        self.ensure_one()
        return self._mission_order_on(fields.Date.context_today(self))


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    mission_date_start = fields.Date(
        string="Start of the order",
        help="Optional while the mission has only one order. First day covered by the order: "
             "the days and expenses of the mission from this date go to it.")
    mission_date_end = fields.Date(
        string="End of the order",
        help="Optional while the mission has only one order. Last day covered by the order.")

    mission_delivery_date = fields.Date(
        string="Delivery date", compute='_compute_mission_delivery_date', store=True,
        help="The delivery date entered on the order, otherwise the end of the order: to "
             "follow the end of the phases and of the orders at a glance.")

    @api.depends('commitment_date', 'mission_date_end')
    def _compute_mission_delivery_date(self):
        for order in self:
            if order.commitment_date:
                order.mission_delivery_date = fields.Datetime.context_timestamp(
                    order, order.commitment_date).date()
            else:
                order.mission_delivery_date = order.mission_date_end

    @api.constrains('mission_date_start', 'mission_date_end')
    def _check_mission_dates(self):
        for order in self:
            if order.mission_date_start and order.mission_date_end \
                    and order.mission_date_end < order.mission_date_start:
                raise ValidationError(_("The end of the order %s precedes its start.", order.name))

    def _mission_covers(self, day):
        self.ensure_one()
        return (not self.mission_date_start or self.mission_date_start <= day) and \
            (not self.mission_date_end or day <= self.mission_date_end)

    def _mission_projects(self):
        """La mission de ces affaires : le projet de l'affaire et ceux de ses lignes."""
        Project = self.env['project.project'].sudo()
        projects = self.sudo().project_id | self.order_line.project_id.sudo()
        names = [n for n in ('sale_order_id', 'reinvoiced_sale_order_id') if n in Project._fields]
        if names and self.ids:
            projects |= Project.search(['|'] * (len(names) - 1) + [(n, 'in', self.ids) for n in names])
        return projects

    # ------------------------------------------------------------------
    # Périodes
    # ------------------------------------------------------------------

    def _mission_note_period(self):
        """(début, fin) lus dans le titre du volet de la note, sinon None."""
        self.ensure_one()
        note = self.note or ''
        found = VOLET_HEADING.search(note)
        groups = (2, 3)
        if not found:
            found, groups = VOLET_PLAN_PERIOD.search(note), (1, 2)
        if not found:
            return None
        try:
            return tuple(datetime.strptime(found.group(i), '%d/%m/%Y').date() for i in groups)
        except ValueError:
            return None

    def _mission_fill_dates_from_note(self):
        """Renseigne les dates vides d'après le titre du volet de la note."""
        for order in self:
            if order.mission_date_start and order.mission_date_end:
                continue
            period = order._mission_note_period()
            if not period:
                continue
            vals = {}
            if not order.mission_date_start:
                vals['mission_date_start'] = period[0]
            if not order.mission_date_end:
                vals['mission_date_end'] = period[1]
            order.sudo().with_context(**{INTERNAL_KEY: INTERNAL}).write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders._mission_check_periods()
        return orders

    def write(self, vals):
        had_half_days = self.filtered('mission_half_days') \
            if 'mission_half_days' in vals and not vals['mission_half_days'] else self.browse()
        result = super().write(vals)
        had_half_days._mission_check_half_entries()
        # Jeton interne : un drapeau de contexte simple pourrait être posé par un client.
        if self.env.context.get(INTERNAL_KEY) != INTERNAL and (
                'project_id' in vals or 'mission_date_start' in vals or 'mission_date_end' in vals):
            self._mission_check_periods()
        return result

    def _mission_check_half_entries(self):
        """Unticking "Half days" is refused while half-day entries not yet in a submitted or validated
        report, nor invoiced, would no longer be allowed."""
        for order in self:
            entries = self.env['hr.leave'].sudo().search([
                ('project_id', 'in', order._mission_projects().ids), ('mission_duration', '=', 'half'),
                ('state', 'not in', ('refuse', 'cancel'))])
            refused = entries.filtered(
                lambda e: not e._mission_lock_reason() and e._mission_days_refusing_duration())
            if refused:
                raise ValidationError(_(
                    "The \"Half days\" box cannot be unticked: half-day entries of the mission are still to be "
                    "billed (%(dates)s). Change them first.",
                    dates=", ".join(format_date(self.env, e.request_date_from)
                                    for e in refused.sorted('request_date_from'))))

    def _mission_check_periods(self):
        """Une mission à plusieurs affaires : périodes renseignées, sans chevauchement."""
        for order in self:
            project = order.project_id.sudo()
            if not project:
                continue
            others = project._mission_all_orders().filtered(lambda o: o != order)
            if not others:
                continue
            group = (order | others).sudo()
            group._mission_fill_dates_from_note()
            group._mission_close_neighbour_periods(order)
            ordered = group.sorted(lambda o: (o.mission_date_start or date.min, o.id))
            # Seule la première affaire peut rester sans début, seule la dernière sans fin.
            missing = group.browse()
            for index, other in enumerate(ordered):
                if (not other.mission_date_start and index) or                         (not other.mission_date_end and index < len(ordered) - 1):
                    missing |= other
            if missing:
                raise ValidationError(_(
                    "The mission \"%(project)s\" has several orders. Fill in the start and end dates "
                    "of each (%(names)s).",
                    project=project.display_name, names=", ".join(missing.mapped('name'))))
            for left, right in zip(ordered, ordered[1:]):
                if (left.mission_date_end or date.max) >= (right.mission_date_start or date.min):
                    raise ValidationError(_(
                        "The periods of the orders %(left)s and %(right)s of the mission \"%(project)s\" "
                        "overlap.", left=left.name, right=right.name,
                        project=project.display_name))

    def _mission_close_neighbour_periods(self, order):
        """Une affaire dont on vient de saisir une date ferme sa voisine sans date.

        Le début saisi fixe la fin de l'affaire précédente (la veille) ; la fin saisie fixe le
        début de la suivante (le lendemain). Rien n'est touché si la voisine a déjà sa date.
        """
        internal = self.with_context(**{INTERNAL_KEY: INTERNAL}).sudo()
        others = (self - order).sudo()
        if order.mission_date_start:
            before = others.filtered(lambda o: not o.mission_date_end and (
                not o.mission_date_start or o.mission_date_start < order.mission_date_start))
            before = before.sorted(lambda o: (o.mission_date_start or date.min, o.id))[-1:]
            if before:
                internal.browse(before.id).write(
                    {'mission_date_end': order.mission_date_start - timedelta(days=1)})
        if order.mission_date_end:
            after = others.filtered(lambda o: not o.mission_date_start and (
                not o.mission_date_end or o.mission_date_end > order.mission_date_end))
            after = after.sorted(lambda o: (o.mission_date_end or date.max, o.id))[:1]
            if after:
                internal.browse(after.id).write(
                    {'mission_date_start': order.mission_date_end + timedelta(days=1)})


class HrExpense(models.Model):
    """Points d'accroche du module expense_scan : sans lui, ces méthodes ne sont jamais appelées."""
    _inherit = 'hr.expense'

    @api.model
    def _expense_scan_orders_of(self, projects):
        """Les affaires confirmées des missions : chacune ne prend que sa période."""
        orders = self.env['sale.order'].sudo()
        for project in projects.sudo():
            orders |= project._mission_all_orders().filtered(lambda o: o.state == 'sale')
        return orders

    @api.model
    def _expense_scan_projects_of(self, order):
        return super()._expense_scan_projects_of(order) | order.sudo()._mission_projects()

    @api.model
    def _expense_scan_in_period(self, expenses, order):
        """Seuls les frais datés dans la période de l'affaire, quand la mission en a plusieurs."""
        return expenses.filtered(lambda e: e.project_id.sudo()._mission_order_on(e.date) == order)
