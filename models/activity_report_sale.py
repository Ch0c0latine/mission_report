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

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.tools import float_compare, format_date, html2plaintext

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

    @api.model
    def _sale_flag_orders(self, problems):
        """A note on the order saying what of the validated days did not reach its lines as expected.

        The nightly synchronisation meets the same facts again: a note already there is not repeated.
        """
        grouped = defaultdict(set)
        for kind, project_id, day, target in problems:
            grouped[(kind, project_id, target)].add(day)
        Order = self.env['sale.order'].sudo()
        for (kind, project_id, target), found in grouped.items():
            mission = self.env['project.project'].sudo().browse(project_id).display_name
            dates = sorted(day for day in found if day)
            period = {'count': len(dates), 'first': dates and format_date(self.env, dates[0]),
                      'last': dates and format_date(self.env, dates[-1])}
            if kind == 'refused':
                line = self.env['sale.order.line'].sudo().browse(target[0])
                order = line.order_id
                text = _("%(mission)s: the delivered quantity of the line \"%(line)s\" could not be written: "
                         "%(error)s", mission=mission, line=line.display_name, error=target[1])
            else:
                order = Order.browse(target)
                if kind == 'unit_day':
                    text = _("%(mission)s: %(count)s day(s) not delivered, from %(first)s to %(last)s: they are "
                             "counted in days while this order is billed per hour.", mission=mission, **period)
                elif kind == 'unit_hour':
                    text = _("%(mission)s: hours of %(count)s day(s) not delivered, from %(first)s to %(last)s: "
                             "they are counted in hours while this order is billed per day.", mission=mission,
                             **period)
                else:
                    text = _("%(mission)s: %(count)s day(s), from %(first)s to %(last)s, outside the period of "
                             "the order or of its lines, counted on the nearest one: check the delivered "
                             "quantities.", mission=mission, **period)
            plain = " ".join(text.split())
            if any(plain in " ".join(html2plaintext(message.body or '').split()) for message in order.message_ids):
                continue
            order.message_post(body=escape(text), message_type='comment', subtype_xmlid='mail.mt_note')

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
    def _sale_line_shares(self, project, days, lines, problems=None):
        """{order line: quantity} that the days ``[(date, value, unit)]`` of a mission give to its ``lines``.

        ``problems`` collects (kind, project id, date, target) for the days that are not delivered
        (unit of the report different from that of the order) or counted outside their period.
        """
        # Jours par groupe de lignes qui se les partagent.
        totals = defaultdict(float)
        for day, value, unit in days:
            order = project._mission_order_on(day)
            order_lines = lines.filtered(lambda l: l.order_id == order)
            if unit != (order.mission_billing_unit or 'day'):
                if order_lines and problems is not None:
                    problems.append(('unit_%s' % unit, project.id, day, order.id))
                continue
            if order_lines and problems is not None:
                dated = order_lines.filtered(lambda l: l.mission_period_start and l.mission_period_end)
                if not order._mission_covers(day) or (dated and not any(
                        l.mission_period_start <= day <= l.mission_period_end for l in dated)):
                    problems.append(('outside', project.id, day, order.id))
            # Une demi-journée au tarif propre : une unité de l'article « demi-journée » de
            # l'affaire, à la place de la demie de la prestation qu'il remplace (celle choisie
            # sur l'article, à défaut la première prestation de l'affaire).
            half_lines = order_lines.filtered(lambda l: l.product_id.mission_half_day)
            order_lines -= half_lines
            replaced = self.env['product.product']
            if half_lines and unit == 'day' and not float_compare(value, 0.5, precision_digits=2):
                chosen = half_lines.product_id.product_tmpl_id.mission_half_day_of_id
                target = order_lines.filtered(lambda l: l.product_id.product_tmpl_id in chosen)
                target = target or order_lines
                replaced = target.sorted(lambda l: (l.sequence, l.id))[:1].product_id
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
        return delivered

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

        What did not reach the lines as expected is noted on the order (see _sale_flag_orders), and
        the draft invoices of a line whose delivered quantity changes get a note.
        """
        if days is None:
            days = self._sale_validated_days()
        ids = set(project_ids) if project_ids is not None else set(days)
        Project = self.env['project.project'].sudo()
        problems = []
        changed = {}
        targets = self.env['sale.order.line'].sudo()
        lines_of = {}
        for project in Project.browse(sorted(ids)).exists():
            lines_of[project.id] = self._sale_lines_of(project)
            targets |= lines_of[project.id]
        # A line can carry several missions: it takes the days of all of them, the ones asked for or not.
        others = set(self._sale_projects_of_lines(targets).ids) & set(days)
        delivered = defaultdict(float)
        missions = defaultdict(list)
        for project in Project.browse(sorted(ids | others)).exists():
            lines = lines_of[project.id] if project.id in lines_of else self._sale_lines_of(project)
            lines -= self._sale_lines_of_other_services(project, lines)
            shares = self._sale_line_shares(project, days.get(project.id, []), lines,
                                            problems if project.id in ids else None)
            for line in lines & targets:
                delivered[line] += shares[line]
                missions[line].append(project)
        for line in targets:
            share = delivered[line]
            if line.mission_qty_manual:
                continue  # corrected by hand: a day offered, a flat fee
            if float_compare(line.qty_delivered, share, precision_digits=2):
                old = line.qty_delivered
                try:
                    with self.env.cr.savepoint():
                        line.with_context(mission_sync_delivered=True).write({'qty_delivered': share})
                except Exception as error:  # noqa: BLE001 - never block a validation
                    _logger.warning("Could not set the delivered days of %s", line.display_name,
                                    exc_info=True)
                    problems.append(('refused', missions[line][0].id, None, (line.id, str(error))))
                    continue
                if len(missions[line]) > 1:
                    self._sale_note_shared(line, missions[line], old, share)
                if line.product_id.invoice_policy == 'delivery':
                    drafts = line.invoice_lines.move_id.filtered(
                        lambda m: m.state == 'draft' and m.move_type == 'out_invoice')
                    for move in drafts:
                        changed.setdefault(move, []).append((line, old, share))
        self._sale_flag_drafts(changed)
        self._sale_flag_orders(problems)

    @api.model
    def _sale_lines_of_other_services(self, project, lines):
        """Lines of an order that are those of another mission: the mission has its own line there, the other
        one a line of another service (a mission has entries). Lines of one service are shared by their
        missions."""
        own = project.sale_line_id
        if own not in lines:
            return self.env['sale.order.line']
        others = self.env['project.project'].sudo().search([
            ('sale_line_id', 'in', own.order_id.order_line.ids), ('id', '!=', project.id)])
        if others:
            entered = self.env['hr.leave'].sudo()._read_group(
                [('project_id', 'in', others.ids)], ['project_id'])
            others &= self.env['project.project'].sudo().union(*[other for other, in entered])
        return others.sale_line_id.filtered(lambda l: l.product_id != own.product_id)

    @api.model
    def _sale_projects_of_lines(self, lines):
        """The missions that may put days on these lines (the reverse of _sale_lines_of)."""
        orders = lines.order_id.with_context(active_test=False)
        if not orders:
            return self.env['project.project']
        return orders._mission_projects() | self.env['project.project'].sudo().with_context(
            active_test=False).search([('sale_line_id', 'in', orders.order_line.ids)])

    @api.model
    def _sale_note_shared(self, line, projects, old, new):
        """The quantity of a line that carries several missions changes: said on its order."""
        format_days = self.env['account.move']._mission_format_days
        line.order_id.message_post(body=escape(_(
            "%(line)s, shared by several missions (%(missions)s): delivered %(old)s, now %(new)s",
            line=line.display_name, missions=", ".join(project.display_name for project in projects),
            old=format_days(old), new=format_days(new))), message_type='comment', subtype_xmlid='mail.mt_note')

    @api.model
    def _sale_flag_drafts(self, changed):
        """A note on each draft invoice made before the validated days of its lines changed."""
        for move, entries in changed.items():
            texts = [_("The validated days of the mission changed after this draft was created: check its "
                       "quantities.")]
            texts += [_("%(line)s: delivered %(old)s, now %(new)s", line=line.display_name,
                        old=move._mission_format_days(old), new=move._mission_format_days(new))
                      for line, old, new in entries]
            move.sudo().message_post(
                body=Markup('<br/>').join(texts), message_type='comment', subtype_xmlid='mail.mt_note')

    @api.model
    def _sale_flag_other_months(self, moves):
        """A note on each new draft invoice whose days lines hold more than the days of its month.

        The delivered quantity is the total of all the validated reports: a report of an earlier
        month validated late goes into the next invoice, labelled with the month of that invoice.
        """
        days = None
        for move in moves.filtered(lambda m: m.move_type == 'out_invoice' and m.mission_month):
            texts = []
            for invoice_line in move.invoice_line_ids:
                line = invoice_line.sale_line_ids[:1].sudo()
                if not line or not line.mission_day_line or line.mission_qty_manual \
                        or line.product_id.invoice_policy != 'delivery':
                    continue
                if days is None:
                    days = self._sale_validated_days()
                months = defaultdict(float)
                projects = line.order_id._mission_projects() | self.env['project.project'].sudo().search(
                    [('sale_line_id', 'in', line.order_id.order_line.ids)])
                for project in projects:
                    lines = self._sale_lines_of(project)
                    by_month = defaultdict(list)
                    for day, value, unit in days.get(project.id, []):
                        by_month[day.replace(day=1)].append((day, value, unit))
                    for month, entries in by_month.items():
                        share = self._sale_line_shares(project, entries, lines).get(line, 0.0)
                        if share:
                            months[month] += share
                in_month = months.get(move.mission_month, 0.0)
                if not months or float_compare(invoice_line.quantity, in_month, precision_digits=2) <= 0:
                    continue
                detail = ", ".join("%s: %s" % (format_date(self.env, month, date_format='MMMM y'),
                                               move._mission_format_days(months[month]))
                                   for month in sorted(months))
                texts.append(_(
                    "%(line)s: %(quantity)s invoiced, of which %(in_month)s validated in %(month)s. The rest "
                    "comes from other months: check the activity reports. Validated days by month: %(detail)s.",
                    line=line.display_name, quantity=move._mission_format_days(invoice_line.quantity),
                    in_month=move._mission_format_days(in_month),
                    month=format_date(self.env, move.mission_month, date_format='MMMM y'), detail=detail))
            if texts:
                move.sudo().message_post(
                    body=Markup('<br/>').join(texts), message_type='comment', subtype_xmlid='mail.mt_note')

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

    def _create_invoices(self, *args, **kwargs):
        moves = super()._create_invoices(*args, **kwargs)
        self.env['mission.activity.report']._sale_flag_other_months(moves.sudo())
        return moves
