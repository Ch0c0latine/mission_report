# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Validated activity reports feed the sales order lines of their missions.

The days of a validated monthly report, per mission, are added up and set as
the delivered quantity of the order line the project belongs to. Nothing is
typed by hand: the next invoice takes the days delivered since the last one.
A report sent back to draft takes its days back.

Une affaire facturée à l'heure prend de même les heures validées : chaque
valeur porte l'unité de sa ligne de compte rendu, et ne va que sur une affaire
de la même unité (un compte rendu validé avant la facturation à l'heure est en
jours).
"""
import logging
from collections import defaultdict

from odoo import api, fields, models
from odoo.tools import float_compare

_logger = logging.getLogger(__name__)


class MissionActivityReport(models.Model):
    _inherit = 'mission.activity.report'

    def action_validate(self):
        result = super().action_validate()
        self._sale_sync_delivered(self._sale_project_ids())
        return result

    def action_reset_to_draft(self):
        # The days leave with the snapshot: note the projects first.
        project_ids = self._sale_project_ids()
        result = super().action_reset_to_draft()
        self._sale_sync_delivered(project_ids)
        return result

    def _sale_project_ids(self):
        """Missions that appear in the figures of these reports."""
        ids = set()
        for report in self:
            data = report.snapshot if report.state == 'validated' and report.snapshot else {}
            ids.update(line.get('project_id') for line in data.get('missions', []) if line.get('project_id'))
        return ids

    @api.model
    def _sale_validated_days(self):
        """{project id: [(date, value, unit)]} over all the validated reports.

        L'unité est « day » ou « hour » ; une ligne sans unité est en jours.
        """
        result = {}
        for report in self.sudo().search([('state', '=', 'validated')]):
            data = report.snapshot or {}
            days = data.get('days', [])
            for line in data.get('missions', []):
                project_id = line.get('project_id')
                if not project_id:
                    continue
                unit = line.get('unit', 'day')
                for day, value in zip(days, line.get('values', [])):
                    if value:
                        result.setdefault(project_id, []).append(
                            (fields.Date.to_date(day['date']), value, unit))
        return result

    @api.model
    def _sale_lines_of(self, project):
        """Day lines of the mission, all orders together.

        Only those without a project, or with this project: an order can carry several
        missions. A line whose project is another one, created by the order itself when it
        was confirmed (the project of a service sold), belongs to the mission of its order
        as long as nobody entered anything on that project: a mission has entries.
        """
        lines = project.sale_line_id
        Line = self.env['sale.order.line'].sudo()
        if 'project_id' in Line._fields:
            lines |= Line.search([('project_id', '=', project.id)])
        for order in project.sudo()._mission_all_orders():
            lines |= order.order_line
        Leave = self.env['hr.leave'].sudo()
        entered = {}

        def another_mission(line):
            other = line.project_id
            if not other or other == project:
                return False
            if line.order_id.project_id != project:
                return True
            if other.id not in entered:
                entered[other.id] = bool(Leave.search_count([('project_id', '=', other.id)], limit=1))
            return entered[other.id]

        return lines.filtered(
            lambda l: l.mission_day_line and l.qty_delivered_method == 'manual' and l.state == 'sale'
            and not another_mission(l))

    @api.model
    def _sale_sync_delivered(self, project_ids=None, days=None):
        """Set the delivered days of the missions' order lines.

        Without ``project_ids``, every mission with a validated report. A day
        goes to the order of the mission whose period contains it, then, for each
        product of that order, to the day line whose period (one month of the volet)
        contains it, or the nearest one. Lines of one product without periods share
        the days in proportion to their ordered quantity ; another product (a daily
        fee, say) takes every day.

        Une affaire à l'heure ne prend que les heures, une affaire au jour que les jours.
        """
        if days is None:
            days = self._sale_validated_days()
        ids = set(project_ids) if project_ids is not None else set(days)
        for project in self.env['project.project'].sudo().browse(sorted(ids)).exists():
            lines = self._sale_lines_of(project)
            # Jours par groupe de lignes qui se les partagent.
            totals = defaultdict(float)
            for day, value, unit in days.get(project.id, []):
                order = project._mission_order_on(day)
                if unit != (order.mission_billing_unit or 'day'):
                    continue
                order_lines = lines.filtered(lambda l: l.order_id == order)
                # Une demi-journée au tarif propre : une unité de l'article « demi-journée » de
                # l'affaire, à la place de la demie de sa première prestation.
                half_lines = order_lines.filtered(lambda l: l.product_id.mission_half_day)
                order_lines -= half_lines
                replaced = self.env['product.product']
                if half_lines and unit == 'day' and not float_compare(value, 0.5, precision_digits=2):
                    replaced = order_lines.sorted(lambda l: (l.sequence, l.id))[:1].product_id
                    totals[half_lines._mission_lines_on(day)] += 1.0
                # Chaque prestation (produit) prend tous les jours : « Assistance » et « Frais par
                # jour travaillé » en reçoivent chacune autant. Seules les lignes d'un même produit
                # (les lignes mensuelles d'un volet, par exemple) se les partagent.
                for product in order_lines.product_id - replaced:
                    product_lines = order_lines.filtered(lambda l: l.product_id == product)
                    totals[product_lines._mission_lines_on(day)] += value
            delivered = defaultdict(float)
            for group, total in totals.items():
                for line, share in group._mission_prorata(total):
                    delivered[line] += share
            for line in lines:
                share = delivered[line]
                if line.mission_qty_manual:
                    continue  # corrected by hand: a day offered, a flat fee
                if float_compare(line.qty_delivered, share, precision_digits=2):
                    try:
                        with self.env.cr.savepoint():
                            line.with_context(mission_sync_delivered=True).write({'qty_delivered': share})
                    except Exception:  # noqa: BLE001 - never block a validation
                        _logger.warning("Could not set the delivered days of %s", line.display_name,
                                        exc_info=True)

    @api.model
    def _cron_sale_sync_delivered(self):
        """Safety net: every mission with a validated report."""
        self._sale_sync_delivered()


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def action_confirm(self):
        result = super().action_confirm()
        # Les journées déjà validées de la période passent sur l'affaire confirmée.
        projects = self.sudo()._mission_projects()
        if projects:
            Report = self.env['mission.activity.report'].sudo()
            days = Report._sale_validated_days()
            project_ids = set(projects.ids) & set(days)
            if project_ids:
                Report._sale_sync_delivered(project_ids, days)
        return result
