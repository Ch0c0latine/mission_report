# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Nouveau volet : l'affaire suivante d'une mission, sur de nouvelles dates.

Un volet est une affaire de la mission qui prend la suite des précédentes. Le
bouton « Nouveau volet » copie l'affaire (client, projet, conditions, lignes)
sur les nouvelles dates : la ligne de journées devient une ligne par mois du
volet, au tarif de l'affaire d'origine, pour les jours ouvrés des intervenants
(jours fériés et congés déjà posés déduits). La description de la prestation et
la phrase sur les frais sont reprises de l'affaire d'origine, la note ne garde
que les conditions ; le devis imprime le titre du volet et le détail par mois.

Un volet facturé à l'heure compte, chaque mois, les heures ouvrées des
intervenants plutôt que leurs jours.
"""
import re
from collections import defaultdict
from datetime import datetime, timedelta

from babel.dates import format_date as babel_format_date
from dateutil.relativedelta import relativedelta
from lxml import etree, html as lxml_html
from markupsafe import Markup, escape

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, is_html_empty
from odoo.tools.misc import babel_locale_parse, format_amount, get_lang

from .activity_report import INTERNAL, INTERNAL_KEY
from .billing_unit import BILLING_UNITS
from .mission_orders import VOLET_HEADING, VOLET_PLAN_PERIOD
from .work_time import hours_by_day, work_intervals

# Ligne de mois du prévisionnel d'une ancienne note : « octobre 2026 : 22 jours travaillés soit … ».
PLAN_MONTH = re.compile(r'^[^\W\d_]+ \d{4} ?: ?[\d.,]+ ?jours?\b', re.IGNORECASE)
# Fin de l'introduction du prévisionnel, passée à la ligne : « de: ».
PLAN_TAIL = re.compile(r'^de ?:?$', re.IGNORECASE)
# Le paragraphe du tarif, l'introduction et les lignes de mois du prévisionnel, quand ils sont dans le
# même bloc que la suite : on les retire du texte et on garde le reste.
PLAN_RATE_SENTENCE = re.compile(r'^Les prestations seront réalisées[^.]*\. ?')
PLAN_INTRO = re.compile(r'^Ce volet concerne la période du \d\d/\d\d/\d{4} au \d\d/\d\d/\d{4} ?:[^:]*?soit[^:]*:? ?',
                        re.IGNORECASE)
PLAN_LINES = re.compile(r'^(?:[^\W\d_]+ \d{4} ?: ?[\d.,]+ ?jours? travaillés? soit ?[\d .,]+ ?(?:EUR|€) ?)+',
                        re.IGNORECASE)
NOTE_BLOCKS = {'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'table', 'blockquote', 'pre'}


def work_days_by_month(env, employees, start, end):
    """{(année, mois): jours} ouvrés des employés de ``start`` à ``end`` inclus.

    Selon le calendrier de travail de chacun, jours fériés déduits, ainsi que
    les congés posés ou demandés (les saisies de mission, elles, ne comptent pas
    comme absence).
    """
    result = defaultdict(float)
    for employee in employees:
        work, _tz = work_intervals(env, employee, start, end, leaves=True)
        if work is None:
            continue
        calendar = employee.resource_calendar_id or employee.company_id.resource_calendar_id
        per_day = calendar.hours_per_day or 8.0
        for day, worked in hours_by_day(work).items():
            result[(day.year, day.month)] += round(min(worked / per_day, 1.0) * 2) / 2
    return dict(result)


def work_hours_by_month(env, employees, start, end):
    """{(année, mois): heures} ouvrées des employés de ``start`` à ``end`` inclus.

    Mêmes règles que work_days_by_month : les heures de travail du calendrier de
    chacun, jours fériés et congés déduits.
    """
    result = defaultdict(float)
    for employee in employees:
        work, _tz = work_intervals(env, employee, start, end, leaves=True)
        for day, worked in hours_by_day(work).items():
            result[(day.year, day.month)] += worked
    return {key: round(value, 2) for key, value in result.items()}


def number(value):
    """9 ou 10,5 ; milliers séparés par une espace."""
    if abs(value - round(value)) < 0.005:
        return f"{int(round(value)):,}".replace(",", " ")
    return f"{value:,.2f}".replace(",", " ").replace(".", ",").rstrip("0")


def _text(value):
    return " ".join((value or "").replace("\xa0", " ").split())


def _note_blocks(note):
    """[(html, texte)] des paragraphes de premier niveau d'une note."""
    try:
        parts = lxml_html.fragments_fromstring(note)
    except (etree.ParserError, ValueError):
        return []
    # Une note entièrement prise dans un seul bloc : ses paragraphes sont à l'intérieur.
    while len(parts) == 1 and not isinstance(parts[0], str) and parts[0].tag == 'div' \
            and any(child.tag in NOTE_BLOCKS for child in parts[0]):
        wrapper = parts[0]
        parts = ([wrapper.text] if wrapper.text else []) + list(wrapper)
    blocks = []
    for part in parts:
        if isinstance(part, str):
            if part.strip():
                blocks.append((str(escape(part)), _text(part)))
            continue
        if not isinstance(part.tag, str):  # commentaire
            continue
        tail, part.tail = part.tail, None
        blocks.append((etree.tostring(part, encoding='unicode', method='html'), _text(part.text_content())))
        if tail and tail.strip():
            blocks.append((str(escape(tail)), _text(tail)))
    return blocks


def _plan_remainder(text):
    """Ce qui reste d'un bloc du prévisionnel une fois l'introduction et les lignes de mois retirées."""
    text = PLAN_RATE_SENTENCE.sub('', text)
    text = PLAN_INTRO.sub('', text)
    text = PLAN_LINES.sub('', text)
    return text.strip()


def strip_plan(value):
    """Un texte sans les lignes de mois du prévisionnel (« juillet 2026 : 22 jours travaillés soit … »).

    Les lignes de l'offre se suffisent pour le prévisionnel : un nouveau volet ne reprend pas
    celui de l'affaire d'origine, ni dans la description, ni dans les frais, ni dans les conditions.
    """
    if is_html_empty(value):
        return value
    blocks = _note_blocks(value)
    kept = [html for html, text in blocks if not PLAN_MONTH.match(text)]
    if not blocks or len(kept) == len(blocks):
        return value
    return "".join(kept) or False


def split_volet_note(note):
    """(description, frais, conditions) d'une note à l'ancienne, None si elle ne se découpe pas.

    Description : les paragraphes avant « Les prestations seront réalisées »,
    sauf le titre du volet ; frais : ce qui suit, avant « Principe de
    facturation » (à défaut « La facturation se fait »), sauf le prévisionnel
    mensuel ; conditions : de là à la fin. Le paragraphe du tarif et le
    prévisionnel sont laissés : le devis les imprime d'après les lignes. Aucun
    autre texte n'est perdu : il va dans la description ou les frais.
    """
    if is_html_empty(note):
        return None
    blocks = _note_blocks(note)
    texts = [text for _html, text in blocks]
    rate = next((i for i, text in enumerate(texts) if text.startswith("Les prestations seront réalisées")), None)
    if rate is None:
        return None
    terms = None
    for marker in ("Principe de facturation", "La facturation se fait"):
        terms = next((i for i in range(rate + 1, len(texts)) if texts[i].startswith(marker)), None)
        if terms is not None:
            break
    if terms is None:
        return None
    description = [i for i in range(rate) if texts[i] and not VOLET_HEADING.search(texts[i])]
    if not description:
        return None
    expenses = []
    for i in [rate] + list(range(rate + 1, terms)):
        text = texts[i]
        if not text:
            continue
        if i == rate or VOLET_PLAN_PERIOD.search(text) or PLAN_MONTH.match(text):
            rest = _plan_remainder(text)
            if rest:
                expenses.append("<div>%s</div>" % escape(rest))
        elif not PLAN_TAIL.match(text):
            expenses.append(blocks[i][0])
    return (
        "".join(blocks[i][0] for i in description),
        "".join(expenses),
        "".join(html for html, _plain in blocks[terms:]),
    )


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    mission_volet_number = fields.Integer(
        string="Phase", copy=False,
        help="Number of the phase of the mission, printed on the quote with the period of the order.")
    mission_description = fields.Html(
        string="Description of the service",
        help="Printed on the quote under the subject of the proposal. Taken over by \"New phase\".")
    mission_expenses_text = fields.Html(
        string="Expenses sentence",
        help="The sentence on expenses, printed on the quote after the price and the "
             "estimated volume. Taken over by \"New phase\".")

    def _volet_day_lines(self):
        """Lignes de journées de l'affaire (ni frais, ni notes)."""
        return self.order_line.filtered('mission_day_line')

    def _volet_legacy(self):
        """Affaire d'avant les champs de prestation : tout est dans la note."""
        self.ensure_one()
        return is_html_empty(self.mission_description) and is_html_empty(self.mission_expenses_text)

    def action_mission_fill_from_note(self):
        """Reprend d'une note à l'ancienne la description, la phrase sur les frais, le numéro du volet
        et les conditions, pour que le devis s'imprime avec les champs de prestation."""
        done = self.browse()
        for order in self:
            if not order._volet_legacy():
                continue
            parts = split_volet_note(order.note)
            if not parts:
                continue
            description, expenses, terms = parts
            vals = {'mission_description': description, 'mission_expenses_text': expenses, 'note': terms}
            heading = VOLET_HEADING.search(order.note or '')
            if heading and not order.mission_volet_number:
                vals['mission_volet_number'] = int(heading.group(1))
            # Les dates du titre ou du prévisionnel, quand l'affaire n'en a pas.
            period = order._mission_note_period()
            if period and not (order.mission_date_start or order.mission_date_end):
                vals.update(mission_date_start=period[0], mission_date_end=period[1])
            order.with_context(**{INTERNAL_KEY: INTERNAL}).write(vals)
            done |= order
        if not done:
            raise UserError(_(
                "The note could not be split (or the service is already filled in): enter the "
                "description and the expenses by hand."))
        return True

    def _volet_workers(self):
        """Les intervenants de la mission : ceux qui ont des saisies, sinon ceux d'une tâche."""
        self.ensure_one()
        projects = self._mission_projects()
        Employee = self.env['hr.employee'].sudo()
        if not projects:
            return Employee
        workers = self.env['hr.leave'].sudo().search([('project_id', 'in', projects.ids)]).employee_id
        if not workers:
            workers = Employee.search([('user_id', 'in', projects.sudo().task_ids.user_ids.ids)])
        return workers.filtered('active')

    def action_mission_new_volet(self):
        self.ensure_one()
        if not self.project_id:
            raise UserError(_("Choose the project of the order first (Other Information tab)."))
        return {
            'type': 'ir.actions.act_window', 'name': _("New phase"),
            'res_model': 'mission.volet.wizard', 'context': {'default_order_id': self.id},
            'view_mode': 'form', 'views': [(False, 'form')], 'target': 'new',
        }


NEWLINE = chr(10)
#: « 01/10/2026 – 31/10/2026 » dans le libellé d'une ligne de journées.
PERIOD_RE = re.compile(r'(\d{2}/\d{2}/\d{4})\s*[–-]\s*(\d{2}/\d{2}/\d{4})')
#: Début du texte de provision d'une ligne de frais de volet (voir ``_volet_lines``), en anglais et en français.
ESTIMATE_RE = re.compile(r"^(Estimate based on the previous phases|Provision estimative d.après les volets précédents)")


def period_in_name(name):
    """(début, fin) lue dans le libellé d'une ligne, ou None."""
    found = PERIOD_RE.findall(name or '')
    if not found:
        return None
    try:
        start, end = (datetime.strptime(day, '%d/%m/%Y').date() for day in found[-1])
    except ValueError:
        return None
    return (start, end) if start <= end else None


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    mission_day_line = fields.Boolean(
        string="Days line", compute='_compute_mission_day_line',
        help="Service counted in days: no re-invoiced expenses, no section or note. The "
             "validated days of the reports make the delivered quantity.")
    mission_qty_manual = fields.Boolean(
        string="Quantity set by hand", copy=False,
        help="The delivered quantity of this days line was corrected by hand (a day offered, a flat fee). "
             "The nightly synchronisation and the validation of the reports leave it alone. "
             "Untick it to give the line back to the validated days.")
    mission_period_start = fields.Date(
        string="Start of period",
        help="Line of one month of the phase: the validated days of this period go to it.")
    mission_period_end = fields.Date(string="End of period")

    @api.depends('display_type', 'is_service', 'product_id.can_be_expensed', 'product_id.mission_hourly',
                 'product_id.mission_flat_fee')
    def _compute_mission_day_line(self):
        for line in self:
            line.mission_day_line = not line.display_type and line.is_service \
                and not line.product_id.can_be_expensed and not line.product_id.mission_hourly \
                and not line.product_id.mission_flat_fee

    @api.constrains('mission_period_start', 'mission_period_end')
    def _check_mission_period(self):
        for line in self:
            if line.mission_period_start and line.mission_period_end \
                    and line.mission_period_end < line.mission_period_start:
                raise ValidationError(_("The end of the period of the line \"%s\" precedes its start.", line.name))

    @api.model_create_multi
    def create(self, vals_list):
        """Une ligne de journées dont le libellé donne la période, sans les champs : ils la prennent."""
        for vals in vals_list:
            if 'name' in vals and not (vals.get('mission_period_start') or vals.get('mission_period_end'))                     and not vals.get('display_type') and vals.get('product_id'):
                product = self.env['product.product'].browse(vals['product_id'])
                period = period_in_name(vals['name']) if product.type == 'service'                     and not product.can_be_expensed else None
                if period:
                    vals['mission_period_start'], vals['mission_period_end'] = period
        return super().create(vals_list)

    def write(self, vals):
        """Libellé et période d'une ligne de journées disent la même chose : le PDF lit la période.

        Changer l'un met l'autre à jour (un libellé qui n'en donne aucune laisse la période).
        """
        # The delivered quantity of an hourly line is typed by hand and is a running total: Odoo
        # invoices the difference with what was invoiced. Typing the hours of the month alone would
        # give a negative quantity on the next invoice, so it is refused.
        if 'qty_delivered' in vals and not self.env.context.get('mission_sync_delivered'):
            for line in self.filtered(lambda l: l.product_id.mission_hourly):
                if float_compare(vals['qty_delivered'], line.qty_invoiced, precision_digits=2) < 0:
                    raise ValidationError(_(
                        "The delivered quantity of the hourly line \"%(line)s\" is the total since the start "
                        "of the order: %(invoiced)s hours are already invoiced, so it cannot go below that.",
                        line=line.name, invoiced=line.qty_invoiced))
        # A delivered quantity typed by a person on a days line is kept: the synchronisation sets
        # its own with the context key below and never overwrites a line flagged by hand.
        if 'qty_delivered' in vals and 'mission_qty_manual' not in vals \
                and not self.env.context.get('mission_sync_delivered'):
            self.filtered('mission_day_line').with_context(mission_sync_delivered=True) \
                .write({'mission_qty_manual': True})
        by_name = 'name' in vals and not ('mission_period_start' in vals or 'mission_period_end' in vals)
        by_period = ('mission_period_start' in vals or 'mission_period_end' in vals) and 'name' not in vals
        result = super().write(vals)
        if by_name:
            for line in self.filtered('mission_day_line'):
                period = period_in_name(line.name)
                if period and period != (line.mission_period_start, line.mission_period_end):
                    line.write({'mission_period_start': period[0], 'mission_period_end': period[1]})
        elif by_period:
            for line in self.filtered('mission_day_line'):
                label = line.mission_period_label()
                found = PERIOD_RE.search(line.name or '')
                if label and found and found.group(0) != label:
                    line.write({'name': PERIOD_RE.sub(label, line.name, count=1)})
        return result

    def _prepare_invoice_line(self, **optional_values):
        """Les frais de la facture sont ceux du mois : pas la provision estimée au devis du volet."""
        values = super()._prepare_invoice_line(**optional_values)
        if self.display_type or not self.product_id.can_be_expensed:
            return values
        lines = (values.get('name') or '').split(NEWLINE)
        if len(lines) > 1 and ESTIMATE_RE.match(lines[1]):
            lang = self.order_id.partner_id.lang or self.env.lang
            # « /mois_annee » est remplacé à la comptabilisation (account.move._mission_fill_month).
            values['name'] = NEWLINE.join([lines[0], self.with_context(lang=lang).env._(
                "Actual expenses of %s", '/mois_annee')])
        return values

    def mission_period_label(self):
        """« 01/10/2026 – 31/10/2026 », vide sans période."""
        self.ensure_one()
        if not (self.mission_period_start and self.mission_period_end):
            return ""
        return "%s – %s" % (self.mission_period_start.strftime('%d/%m/%Y'),
                            self.mission_period_end.strftime('%d/%m/%Y'))

    def mission_quantity_label(self):
        """« 22 jours » pour des lignes de journées (leur total), « 22 heures » pour une affaire
        à l'heure, sinon la quantité et son unité."""
        quantity = sum(self.mapped('product_uom_qty'))
        if self and all(line.product_id.mission_flat_fee and not line.display_type for line in self):
            return _("Flat fee") if quantity == 1 else _("%s flat fees", number(quantity))
        if self and all(line.product_id.mission_hourly and not line.display_type for line in self):
            return "%s h" % number(quantity)  # remote assistance billed by the hour, apart from the days
        if self and all(line.mission_day_line and line.product_id.mission_half_day for line in self):
            return number(quantity)  # half days: the quantity alone, the product says "half day"
        if self and all(self.mapped('mission_day_line')):
            return "%s %s" % (number(quantity), self[:1].order_id.mission_unit_label(plural=quantity >= 2))
        return ("%s %s" % (number(quantity), self[:1].product_uom_id.name or "")).strip()

    def _mission_lines_on(self, day):
        """Les lignes qui prennent ce jour : celles dont la période le contient, sinon les plus proches.

        Sans période sur aucune ligne : toutes.
        """
        dated = self.filtered(lambda l: l.mission_period_start and l.mission_period_end)
        if not dated:
            return self

        def distance(line):
            if day < line.mission_period_start:
                return (line.mission_period_start - day).days
            return max((day - line.mission_period_end).days, 0)

        nearest = min(distance(line) for line in dated)
        return dated.filtered(lambda l: distance(l) == nearest)

    def _mission_prorata(self, total):
        """[(ligne, part)] : ``total`` réparti au prorata des quantités commandées.

        Les arrondis au centième portent sur le cumul : chaque part reste à un centième de sa
        valeur exacte et la somme fait le total (la dernière ne reçoit pas les arrondis des autres).
        """
        lines = self.sorted(lambda l: (l.sequence, l.id))
        quantity = sum(lines.mapped('product_uom_qty'))
        shares, given, weight = [], 0.0, 0.0
        for index, line in enumerate(lines):
            weight += line.product_uom_qty / quantity if quantity else 1.0 / len(lines)
            upto = round(total if index == len(lines) - 1 else total * weight, 2)
            shares.append((line, round(upto - given, 2)))
            given = upto
        return shares


class MissionVoletWizard(models.TransientModel):
    _name = 'mission.volet.wizard'
    # hr.mixin : voir mission.igd.wizard.
    _inherit = ['hr.mixin']
    _description = "New phase of an order"

    order_id = fields.Many2one('sale.order', string="Original order", required=True, readonly=True)
    employee_ids = fields.Many2many(
        'hr.employee', 'mission_volet_wizard_employee_rel', 'wizard_id', 'employee_id',
        string="People involved",
        help="The working days of the phase are those of these people.")
    date_start = fields.Date(string="Start of the phase", required=True)
    date_end = fields.Date(string="End of the phase", required=True)
    needs_source_dates = fields.Boolean(compute='_compute_needs_source_dates')
    source_date_start = fields.Date(string="Start of the original order")
    source_date_end = fields.Date(string="End of the original order")
    mission_billing_unit = fields.Selection(
        BILLING_UNITS, string="Billing", required=True, default='day',
        help="That of the original order by default. Per hour: each month counts the working "
             "hours of the people involved.")
    unit_warning = fields.Char(string="Unit warning", compute='_compute_unit_warning')
    days = fields.Float(string="Planned quantity", compute='_compute_plan',
                        help="Working days, or working hours for a phase billed per hour.")
    plan = fields.Html(string="Estimate", compute='_compute_plan', sanitize=False)
    warning = fields.Char(compute='_compute_plan')
    note_warning = fields.Char(compute='_compute_note_warning')

    # -- valeurs par défaut ------------------------------------------------

    @api.model
    def _default_start(self, order):
        """Le lendemain de la fin de la dernière affaire de la mission, sinon le mois suivant."""
        if not order.project_id:
            return False
        ends = []
        for other in order.project_id.sudo()._mission_all_orders():
            period = other._mission_note_period()
            end = other.mission_date_end or (period and period[1])
            if end:
                ends.append(end)
        if ends:
            return max(ends) + timedelta(days=1)
        return (fields.Date.context_today(self) + relativedelta(months=1)).replace(day=1)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        order = self.env['sale.order'].browse(res.get('order_id') or self.env.context.get('default_order_id'))
        if order:
            res['order_id'] = order.id
            res['mission_billing_unit'] = order.mission_billing_unit or 'day'
            res['employee_ids'] = [(6, 0, order._volet_workers().ids)]
            start = self._default_start(order)
            if start:
                res['date_start'] = start
                res['date_end'] = start + relativedelta(months=6) - timedelta(days=1)
            period = order._mission_note_period()
            res['source_date_start'] = order.mission_date_start or (period and period[0]) \
                or (order.date_order and order.date_order.date())
            res['source_date_end'] = order.mission_date_end or (period and period[1]) \
                or (start - timedelta(days=1) if start else False)
        return res

    @api.depends('order_id')
    def _compute_needs_source_dates(self):
        for wizard in self:
            order = wizard.order_id
            period = order._mission_note_period() if order else None
            wizard.needs_source_dates = bool(order) and not period and not (
                order.mission_date_start and order.mission_date_end)

    @api.depends('order_id', 'mission_billing_unit')
    def _compute_unit_warning(self):
        for wizard in self:
            changed = wizard.order_id and wizard.mission_billing_unit \
                and wizard.mission_billing_unit != (wizard.order_id.mission_billing_unit or 'day')
            wizard.unit_warning = changed and _(
                "The lines of the phase take over the unit and the price of the original order: "
                "switch them to %s, at a %s price, in the new phase.",
                _("in hours") if wizard.mission_billing_unit == 'hour' else _("in days"),
                _("schedule") if wizard.mission_billing_unit == 'hour' else _("daily")) or False

    @api.depends('order_id')
    def _compute_note_warning(self):
        for wizard in self:
            order = wizard.order_id
            wizard.note_warning = bool(order) and order._volet_legacy() and not is_html_empty(order.note) \
                and not split_volet_note(order.note) and _(
                    "The note of the original order could not be split: it will be copied as it is "
                    "(title and estimate of the previous phase included), and the description of the "
                    "service and the expenses will stay empty. Fill them in on the Service tab of "
                    "the new phase.") or False

    # -- prévisionnel --------------------------------------------------------

    def _rate(self):
        """Tarif de l'affaire, journalier ou horaire : celui de sa ligne de journées (moyenne pondérée s'il y
        en a plusieurs)."""
        lines = self.order_id._volet_day_lines()
        quantity = sum(lines.mapped('product_uom_qty'))
        if not lines:
            return 0.0
        if quantity:
            return sum(l.price_unit * l.product_uom_qty for l in lines) / quantity
        return lines[0].price_unit

    def _months(self):
        """[(premier jour du mois, jours ouvrés)] du volet ; des heures ouvrées pour un volet à l'heure."""
        self.ensure_one()
        if not self.date_start or not self.date_end or self.date_end < self.date_start:
            return []
        count = work_hours_by_month if self.mission_billing_unit == 'hour' else work_days_by_month
        by_month = count(self.env, self.employee_ids, self.date_start, self.date_end)
        return [(fields.Date.to_date("%d-%02d-01" % key), value) for key, value in sorted(by_month.items())]

    def _missing_holiday_years(self):
        """Les années du volet sans aucun jour férié saisi."""
        self.ensure_one()
        if not self.date_start or not self.date_end or self.date_end < self.date_start:
            return []
        Leaves = self.env['resource.calendar.leaves'].sudo()
        return [
            year for year in range(self.date_start.year, self.date_end.year + 1)
            if not Leaves.search_count([
                ('resource_id', '=', False), ('holiday_id', '=', False),
                ('date_from', '>=', '%s-01-01 00:00:00' % year),
                ('date_from', '<=', '%s-12-31 23:59:59' % year)])]

    def _holidays_warning(self):
        """Une année sans aucun jour férié saisi : ils compteraient comme des jours travaillés."""
        missing = self._missing_holiday_years()
        if not missing:
            return False
        return _("No public holiday is entered for %s: they would count as working days.",
                 ", ".join(map(str, missing)))

    def action_generate_holidays(self):
        """Les jours fériés français des années du volet qui n'en ont pas, sans quitter l'assistant."""
        self.ensure_one()
        company = self.order_id.company_id or self.env.company
        for year in self._missing_holiday_years():
            self.env['mission.public.holiday.wizard'].create({'year': year, 'company_id': company.id})._generate()
        self._compute_plan()
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'views': [(False, 'form')], 'target': 'new',
        }

    @api.depends('employee_ids', 'date_start', 'date_end', 'order_id', 'mission_billing_unit')
    @api.depends_context('lang')
    def _compute_plan(self):
        lang = babel_locale_parse(get_lang(self.env).code)
        for wizard in self:
            months = wizard._months()
            total = sum(days for _month, days in months)
            wizard.days = total
            wizard.warning = wizard._holidays_warning()
            rate = wizard.order_id and wizard._rate()
            currency = wizard.order_id.currency_id
            rows = Markup().join(
                Markup("<tr><td>%s</td><td class='text-end'>%s</td><td class='text-end'>%s</td></tr>") % (
                    babel_format_date(month, 'LLLL yyyy', locale=lang), number(days),
                    format_amount(wizard.env, days * rate, currency))
                for month, days in months)
            wizard.plan = Markup(
                "<table class='table table-sm'><thead><tr><th>%s</th><th class='text-end'>%s</th>"
                "<th class='text-end'>%s</th></tr></thead><tbody>%s</tbody>"
                "<tfoot><tr><th>%s</th><th class='text-end'>%s</th><th class='text-end'>%s</th></tr></tfoot></table>"
            ) % (_("Month"), _("Hours") if wizard.mission_billing_unit == 'hour' else _("Days"),
                 _("Amount excl. tax"), rows, _("Total"), number(total),
                 format_amount(wizard.env, total * rate, currency)) if months else False

    # -- création ------------------------------------------------------------

    def _volet_number(self):
        """Le plus grand numéro de volet de la mission, plus un.

        Numéros des affaires et titres de leur note, affaires annulées et
        affaires rattachées par leurs seules lignes comprises ; au moins le
        nombre d'affaires.
        """
        project = self.order_id.project_id.sudo()
        orders = self.env['sale.order'].sudo().search([('project_id', '=', project.id)]) \
            | project._mission_all_orders() | self.order_id.sudo()
        numbers = [o.mission_volet_number for o in orders if o.mission_volet_number]
        numbers += [int(found.group(1)) for found in (VOLET_HEADING.search(o.note or '') for o in orders) if found]
        return max(numbers + [len(orders)]) + 1

    def _expense_estimate(self):
        """(provision, tarif, jours, frais) : les frais de mission des volets précédents, au prorata des jours.

        Le tarif est la moyenne des frais déjà engagés (facturés, sinon livrés) par jour (ou par
        heure) travaillé des volets précédents ; la provision du nouveau volet est ce tarif
        multiplié par ses jours. Sans frais ni jours passés : False, la ligne repart de zéro.
        """
        self.ensure_one()
        unit = self.mission_billing_unit or 'day'
        previous = self.order_id.project_id.sudo()._mission_all_orders() | self.order_id.sudo()
        spent = worked = 0.0
        for order in previous.filtered(lambda o: (o.mission_billing_unit or 'day') == unit):
            lines = order.order_line.filtered(lambda l: not l.display_type)
            spent += sum(max(l.qty_invoiced, l.qty_delivered) * l.price_unit
                         for l in lines if l.product_id.can_be_expensed)
            day_lines = lines.filtered(lambda l: l.mission_day_line and not l.product_id.mission_half_day)
            if day_lines:
                first = day_lines[:1].product_id
                worked += sum(day_lines.filtered(lambda l: l.product_id == first).mapped('qty_delivered'))
        if spent <= 0 or worked <= 0 or self.days <= 0:
            return False
        rate = spent / worked
        return round(rate * self.days, 2), rate, worked, spent

    def _volet_lines(self):
        """Les lignes du nouveau volet : celles de l'affaire d'origine, la ligne de journées en une par mois.

        Chaque mois prend ses jours ouvrés (ses heures ouvrées pour un volet à
        l'heure), dans l'unité et au prix de l'affaire d'origine : chaque prestation les
        reprend tous, et ne les partage qu'entre ses propres lignes (prix différents) au
        prorata des quantités ; les frais repartent de zéro.
        """
        order = self.order_id
        estimate = self._expense_estimate()
        months = [(month, days) for month, days in self._months() if days]
        lines = order._get_copiable_order_lines().sorted(lambda l: (l.sequence, l.id))
        groups = defaultdict(lambda: self.env['sale.order.line'])
        for line in lines.filtered(lambda l: l.mission_day_line and not l.product_id.mission_half_day):
            groups[(line.product_id, line.price_unit)] |= line
        # Chaque produit reprend tous les jours de la période ; ses lignes (un prix différent) se
        # les partagent au prorata de leurs quantités.
        totals = defaultdict(float)
        for (product, _price), group in groups.items():
            totals[product] += sum(group.mapped('product_uom_qty'))
        commands, done = [], set()
        for line in lines:
            if not line.mission_day_line or line.product_id.mission_half_day:
                vals = line.copy_data({'sequence': len(commands) + 1})[0]
                # Les demi-journées ne se prévoient pas : la ligne repart de zéro.
                if not line.display_type and line.product_id.mission_half_day:
                    vals['product_uom_qty'] = 0.0
                if not line.display_type and line.product_id.can_be_expensed:
                    vals['product_uom_qty'] = 0.0
                    if line.price_unit and estimate:
                        provision, rate, worked, spent = estimate
                        vals['product_uom_qty'] = round(provision / line.price_unit, 2)
                        unit = _("hours") if self.mission_billing_unit == 'hour' else _("days")
                        vals['name'] = _(
                            "%(name)s\n"
                            "Estimate based on the previous phases: %(rate)s per %(one)s worked (%(spent)s "
                            "for %(worked)s %(unit)s), for %(days)s %(unit)s.",
                            name=(line.name or '').split('\n')[0],
                            rate=format_amount(self.env, rate, order.currency_id),
                            one=_("hour") if self.mission_billing_unit == 'hour' else _("day"),
                            spent=format_amount(self.env, spent, order.currency_id),
                            worked=number(worked), days=number(self.days), unit=unit)
                commands.append(Command.create(vals))
                continue
            key = (line.product_id, line.price_unit)
            if key in done:
                continue
            done.add(key)
            group = groups[key]
            total = totals[line.product_id]
            siblings = [key for key in groups if key[0] == line.product_id]
            share = sum(group.mapped('product_uom_qty')) / total if total else 1.0 / len(siblings)
            name = line.product_id.with_context(lang=order.partner_id.lang).display_name
            for month, days in months:
                first = max(month, self.date_start)
                last = min(month + relativedelta(months=1, days=-1), self.date_end)
                period = "%s – %s" % (first.strftime('%d/%m/%Y'), last.strftime('%d/%m/%Y'))
                commands.append(Command.create(line.copy_data({
                    'sequence': len(commands) + 1,
                    'name': "%s\n%s" % (name, period),
                    'product_uom_qty': round(days * share, 2),
                    'price_unit': line.price_unit,
                    'mission_period_start': first,
                    'mission_period_end': last,
                })[0]))
        return commands

    def _template_vals(self, order):
        """Le modèle de devis du nouveau volet : celui de l'affaire d'origine, à défaut celui de la
        société. Il n'est qu'indiqué : les lignes et la note, déjà reprises, ne sont pas touchées."""
        if 'sale_order_template_id' not in order._fields:
            return {}
        template = order.sale_order_template_id
        if not template and 'sale_order_template_id' in order.company_id._fields:
            template = order.company_id.sale_order_template_id
        return {'sale_order_template_id': template.id} if template else {}

    def action_create(self):
        self.ensure_one()
        order = self.order_id
        if self.date_end < self.date_start:
            raise UserError(_("The end of the phase precedes its start."))
        if not self.employee_ids:
            raise UserError(_(
                "Choose at least one person: their working days give the estimate of the phase."))
        if not self.days:
            raise UserError(_(
                "No working day in this period for the chosen people: check the dates and their "
                "work schedule."))
        if self.needs_source_dates:
            if not (self.source_date_start and self.source_date_end):
                raise UserError(_("Fill in the dates of the original order."))
            order.with_context(**{INTERNAL_KEY: INTERNAL}).write({
                'mission_date_start': self.source_date_start, 'mission_date_end': self.source_date_end})
        description, expenses, note = order.mission_description, order.mission_expenses_text, order.note
        if order._volet_legacy():
            # Affaire à l'ancienne : description, frais et conditions sont tirés de sa note.
            parts = split_volet_note(order.note)
            if parts:
                description, expenses, note = parts
        description, expenses, note = strip_plan(description), strip_plan(expenses), strip_plan(note)
        new = order.copy({
            'project_id': order.project_id.id,
            'mission_date_start': self.date_start,
            'mission_date_end': self.date_end,
            'mission_volet_number': self._volet_number(),
            'mission_billing_unit': self.mission_billing_unit,
            **self._template_vals(order),
            'mission_description': description,
            'mission_expenses_text': expenses,
            'note': note,
            'date_order': fields.Datetime.now(),
            'order_line': self._volet_lines(),
        })
        new.message_post(body=_("Phase created from %s.", order.name))
        return {
            'type': 'ir.actions.act_window', 'res_model': 'sale.order', 'res_id': new.id,
            'view_mode': 'form', 'views': [(False, 'form')], 'target': 'current',
        }
