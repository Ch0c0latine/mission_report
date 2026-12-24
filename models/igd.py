# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Indemnités de grand déplacement (IGD) d'un mois, d'après un montant moyen prévu.

Sur une mission, un montant moyen d'IGD par mois peut être convenu. Pour le
rapport d'activité d'un salarié, les IGD du mois sont créées en notes de frais :

* d'abord l'IGD logement, jour de présence après jour de présence ;
* puis, s'il manque encore, l'IGD repas, sur les jours de présence sans repas
  au réel ;
* jusqu'à approcher au mieux le montant prévu ; un mois en dessous est rattrapé
  les mois suivants, un mois sans présence ne compte pas.

Les montants sont ceux des catégories IGD (barème Urssaf, révisé chaque année
sur la catégorie). Le montant prévu ne figure que sur la fiche de la mission,
visible des seuls administrateurs ; il n'est imprimé nulle part, et le détail
mensuel (part du mois, rattrapage, reste) n'est donné qu'à eux.
"""
from datetime import date

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare, float_is_zero, float_round, format_date
from odoo.tools.misc import format_amount
from odoo.tools.safe_eval import safe_eval

IGD_GROUP = 'base.group_system'

#: Jours d'un mois qui reçoivent une IGD, au choix de la mission.
BASIS = [('worked', "Days worked"), ('calendar', "Calendar days")]
BASIS_HELP = (
    "Days worked: one allowance per day entered on the mission.\n"
    "Calendar days: every day of the month between the first and the last day "
    "entered, weekends, public holidays and time off included.\n"
    "\n"
    "The setting belongs to the mission: another mission of the same employee, or "
    "another person on another mission, can be paid on another basis.")


class ResCompany(models.Model):
    _inherit = 'res.company'

    igd_lodging_product_id = fields.Many2one(
        'product.product', string="Lodging IGD category", groups=IGD_GROUP,
        domain="[('can_be_expensed', '=', True)]")
    igd_meal_product_id = fields.Many2one(
        'product.product', string="Meal IGD category", groups=IGD_GROUP,
        domain="[('can_be_expensed', '=', True)]")
    igd_expat_product_id = fields.Many2one(
        'product.product', string="Expatriation allowance category", groups=IGD_GROUP,
        domain="[('can_be_expensed', '=', True)]",
        help="Allowances for long-term assignments abroad (expatriation allowance). Counted "
             "among the IGD for the expense filter.")
    igd_real_meal_product_ids = fields.Many2many(
        'product.product', 'res_company_igd_real_meal_rel', 'company_id', 'product_id',
        string="Actual meal categories", groups=IGD_GROUP,
        domain="[('can_be_expensed', '=', True)]",
        help="A day that carries an actual meal gets no meal IGD.")


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    # Les catégories d'IGD se règlent dans Paramètres › Activité (réservé aux administrateurs).
    igd_lodging_product_id = fields.Many2one(
        related='company_id.igd_lodging_product_id', readonly=False)
    igd_meal_product_id = fields.Many2one(
        related='company_id.igd_meal_product_id', readonly=False)
    igd_expat_product_id = fields.Many2one(
        related='company_id.igd_expat_product_id', readonly=False)
    igd_real_meal_product_ids = fields.Many2many(
        related='company_id.igd_real_meal_product_ids', readonly=False)


class ProjectProject(models.Model):
    _inherit = 'project.project'

    igd_monthly_budget = fields.Monetary(
        string="Average monthly IGD planned", groups=IGD_GROUP,
        currency_field='igd_currency_id',
        help="Average IGD to pay per month of presence on this mission.")
    igd_start = fields.Date(
        string="IGD from", groups=IGD_GROUP,
        help="First month taken into account for the catch-up. Empty: from the start.")
    igd_lodging_basis = fields.Selection(
        BASIS, string="Lodging IGD on", default='worked', required=True, groups=IGD_GROUP,
        help=BASIS_HELP)
    igd_meal_basis = fields.Selection(
        BASIS, string="Meal IGD on", default='worked', required=True, groups=IGD_GROUP,
        help=BASIS_HELP)
    igd_currency_id = fields.Many2one(
        'res.currency', compute='_compute_igd_currency_id', groups=IGD_GROUP)
    igd_adjustment_ids = fields.One2many(
        'mission.igd.adjustment', 'project_id', string="Quota adjustments", groups=IGD_GROUP,
        help="Months in which the IGD quota of an employee differs from the planned amount.")
    igd_position_ids = fields.One2many(
        'mission.igd.position', 'project_id', string="Quota position", groups=IGD_GROUP,
        help="Where each employee stands with the IGD quota of this mission, as of the last month generated.")

    def action_igd_refresh_position(self):
        """Recompute the position of every employee who has IGD on the mission.

        The position is kept each time the IGD of a month are generated; this one also covers the IGD
        created before it existed, from the last month in which each employee has some.
        """
        Expense = self.env['hr.expense'].sudo()
        Position = self.env['mission.igd.position'].sudo()
        company = self.env.company
        products = (company.igd_lodging_product_id | company.igd_meal_product_id).ids
        for project in self.filtered('igd_monthly_budget'):
            domain = [('project_id', '=', project.id), ('product_id', 'in', products), ('state', '!=', 'refused')]
            if project.igd_start:
                domain.append(('date', '>=', project.igd_start.replace(day=1)))
            last = {}
            for expense in Expense.search(domain):
                if expense.date and expense.date > last.get(expense.employee_id, date.min):
                    last[expense.employee_id] = expense.date
            for employee, day in last.items():
                month = day.replace(day=1)
                report = self.env['mission.activity.report'].sudo().new({'employee_id': employee.id, 'date_from': month})
                Position._igd_keep(project, employee, month, report._igd_months_with_presence(project))
        return True

    def _compute_igd_currency_id(self):
        for project in self:
            project.igd_currency_id = project.company_id.currency_id or self.env.company.currency_id


class MissionIgdPosition(models.Model):
    _name = 'mission.igd.position'
    _description = "IGD quota position of an employee on a mission"
    _order = 'project_id, employee_id'

    _unique_position = models.Constraint(
        'unique (project_id, employee_id)', "An employee has one position per mission.")

    project_id = fields.Many2one(
        'project.project', string="Mission", required=True, ondelete='cascade', index=True)
    employee_id = fields.Many2one(
        'hr.employee', string="Employee", required=True, ondelete='cascade', index=True)
    last_month = fields.Date(string="Last month generated", readonly=True)
    months = fields.Integer(string="Months counted", readonly=True)
    currency_id = fields.Many2one('res.currency', compute='_compute_igd_amounts')
    quota = fields.Monetary(string="Quota to date", compute='_compute_igd_amounts', currency_field='currency_id')
    adjustment = fields.Monetary(string="Adjustments", compute='_compute_igd_amounts', currency_field='currency_id')
    paid = fields.Monetary(string="IGD created", compute='_compute_igd_amounts', currency_field='currency_id')
    balance = fields.Monetary(
        string="To catch up", compute='_compute_igd_amounts', currency_field='currency_id',
        help="Quota to date plus the adjustments, minus the IGD created. Positive: still to catch up over "
             "the coming months. Negative: paid in advance, deducted from the following months.")
    unbacked = fields.Monetary(
        string="Without days", compute='_compute_igd_amounts', currency_field='currency_id',
        help="IGD created in months with no day entered on the mission and no adjustment: these months "
             "count for no quota. Enter the days of the month, or an adjustment, or remove these IGD.")

    @api.depends('project_id.igd_monthly_budget', 'project_id.igd_start', 'months', 'last_month')
    def _compute_igd_amounts(self):
        company = self.env.company
        products = (company.igd_lodging_product_id | company.igd_meal_product_id).ids
        Report = self.env['mission.activity.report'].sudo()
        for position in self:
            project = position.project_id
            position.currency_id = project.company_id.currency_id or company.currency_id
            position.quota = project.igd_monthly_budget * position.months
            if not position.last_month:
                position.adjustment = position.paid = position.balance = position.unbacked = 0.0
                continue
            since = [('month', '>=', project.igd_start.replace(day=1))] if project.igd_start else []
            adjustments = self.env['mission.igd.adjustment'].sudo().search([
                ('project_id', '=', project.id), ('employee_id', '=', position.employee_id.id),
                ('month', '<=', position.last_month)] + since)
            position.adjustment = sum(adjustments.mapped('amount'))
            end = fields.Date.end_of(position.last_month, 'month')
            since = [('date', '>=', project.igd_start.replace(day=1))] if project.igd_start else []
            expenses = self.env['hr.expense'].sudo().search([
                ('employee_id', '=', position.employee_id.id), ('project_id', '=', project.id),
                ('product_id', 'in', products), ('state', '!=', 'refused'), ('date', '<=', end)] + since)
            position.paid = sum(expenses.mapped('total_amount'))
            position.balance = position.quota + position.adjustment - position.paid
            adjusted = {adjustment.month.replace(day=1) for adjustment in adjustments}
            by_month = {}
            for expense in expenses:
                month = expense.date.replace(day=1)
                by_month[month] = by_month.get(month, 0.0) + expense.total_amount
            position.unbacked = sum(
                amount for month, amount in by_month.items()
                if month not in adjusted
                and not Report._igd_report_of(position.employee_id, month)._igd_has_presence(project))

    @api.model
    def _igd_keep(self, project, employee, month, months):
        """Note the months counted for the employee on the mission, as of the month generated."""
        position = self.sudo().search([('project_id', '=', project.id), ('employee_id', '=', employee.id)], limit=1)
        values = {'last_month': month, 'months': months}
        if position:
            # A month generated again, or an earlier one: the latest wins.
            if not position.last_month or position.last_month <= month:
                position.write(values)
        else:
            self.sudo().create(dict(values, project_id=project.id, employee_id=employee.id))


class MissionIgdAdjustment(models.Model):
    _name = 'mission.igd.adjustment'
    _description = "IGD quota adjustment of a month"
    _order = 'month desc, id'
    _rec_name = 'month'

    project_id = fields.Many2one(
        'project.project', string="Mission", required=True, ondelete='cascade', index=True)
    employee_id = fields.Many2one(
        'hr.employee', string="Employee", required=True, ondelete='cascade', index=True)
    month = fields.Date(
        string="Month", required=True, default=lambda self: fields.Date.context_today(self),
        help="Any day of the month: only the month counts.")
    amount = fields.Monetary(
        string="Adjustment", required=True, currency_field='currency_id',
        help="Amount added to the quota of the month, negative to reduce it. What it makes "
             "get paid beyond is not taken back in the following months as an advance.\n"
             "\n"
             "A month with no day entered counts for no quota: enter the total amount it "
             "entitles to - the monthly quota if the lodging runs during time off - and not "
             "only the balance left to pay.")
    currency_id = fields.Many2one('res.currency', compute='_compute_currency_id')
    reason = fields.Char(string="Reason")

    def _compute_currency_id(self):
        for adjustment in self:
            company = adjustment.project_id.company_id or self.env.company
            adjustment.currency_id = company.currency_id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('month'):
                vals['month'] = fields.Date.to_date(vals['month']).replace(day=1)
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('month'):
            vals['month'] = fields.Date.to_date(vals['month']).replace(day=1)
        return super().write(vals)


class HrExpense(models.Model):
    _inherit = 'hr.expense'

    # La mission de la dépense. Odoo ne la déclare pas ; expense_scan déclare le même champ
    # (libellé, aide, suppression) : sans attribut ici, sa définition reste la sienne quand il
    # est installé, et la colonne survit à la désinstallation de l'un ou de l'autre.
    project_id = fields.Many2one('project.project')
    igd_generated = fields.Boolean(readonly=True, copy=False, groups=IGD_GROUP)

    # Une IGD ne porte pas de TVA récupérable : saisie à la main, ou passée dans une catégorie IGD,
    # la dépense ne prend pas la taxe d'achat par défaut de l'article.

    @api.depends('product_id', 'company_id')
    def _compute_tax_ids(self):
        super()._compute_tax_ids()
        self.filtered(lambda e: e.product_id.igd_category).tax_ids = [(5, 0, 0)]

    @api.onchange('product_id')
    def _onchange_igd_no_receipt_tax(self):
        """La TVA du justificatif (expense_scan) saisie avant le changement de catégorie tombe avec la taxe."""
        if 'scan_tax_amount' in self._fields and self.product_id.igd_category:
            self.scan_tax_amount = 0.0

    @api.model_create_multi
    def create(self, vals_list):
        expenses = super().create(vals_list)
        expenses._igd_not_reinvoiced()
        expenses._igd_give_way()
        expenses._igd_check_one_meal()
        return expenses

    def write(self, vals):
        result = super().write(vals)
        if 'product_id' in vals and 'scan_tax_amount' in self._fields and 'scan_tax_amount' not in vals:
            self.filtered(lambda e: e.scan_tax_amount and not e.tax_ids and e.product_id.igd_category
                          ).scan_tax_amount = 0.0
        if 'product_id' in vals and 'reinvoice_mode' not in vals:
            self._igd_not_reinvoiced()
        moved = {'product_id', 'date', 'employee_id'} & set(vals)
        if moved:
            self._igd_give_way()
        if moved or vals.get('approval_state') in ('submitted', 'approved'):
            self._igd_check_one_meal()
        return result

    # Un repas par jour : au réel ou à l'indemnité, jamais les deux. La génération écarte déjà les
    # jours de repas au réel ; le repas saisi après elle, ou une indemnité saisie à la main, sont
    # tenus ici.

    def _igd_same_day(self, products, states=None):
        """Les dépenses du même salarié, le même jour, dans ces articles (refusées exclues)."""
        self.ensure_one()
        domain = [('employee_id', '=', self.employee_id.id), ('date', '=', self.date),
                  ('product_id', 'in', products.ids), ('id', '!=', self.id), ('state', '!=', 'refused')]
        if states:
            domain.append(('state', 'in', states))
        return self.env['hr.expense'].sudo().search(domain)

    def _igd_real_meals_only(self):
        """Les repas au réel parmi ces dépenses."""
        return self.sudo().filtered(
            lambda e: e.date and e.employee_id and e.state != 'refused'
            and e.product_id in e.company_id.igd_real_meal_product_ids)

    def _igd_give_way(self):
        """Un repas au réel arrive un jour qui a une indemnité repas générée et encore en brouillon :
        l'indemnité est retirée, et le repas le dit."""
        for meal in self._igd_real_meals_only():
            allowance = meal.company_id.igd_meal_product_id
            if not allowance:
                continue
            drafts = meal._igd_same_day(allowance, ('draft',)).filtered('igd_generated')
            if drafts:
                drafts.unlink()
                meal.message_post(
                    body=_("The draft meal allowance of %s was removed: a meal is claimed at actual cost that day.",
                           format_date(self.env, meal.date)),
                    message_type='comment', subtype_xmlid='mail.mt_note')

    def _igd_check_one_meal(self):
        """Ni indemnité repas ni repas au réel ne se soumet ou s'approuve quand l'autre tient le jour."""
        for expense in self.sudo().filtered(lambda e: e.state in ('submitted', 'approved') and e.date):
            company = expense.company_id
            allowance, reals = company.igd_meal_product_id, company.igd_real_meal_product_ids
            if allowance and expense.product_id == allowance:
                meals = expense._igd_same_day(reals) if reals else expense.browse()
                if meals:
                    raise UserError(_(
                        "A meal is claimed at actual cost on %(date)s (%(name)s): the meal allowance of that day "
                        "cannot be submitted or approved. Delete or refuse it.",
                        date=format_date(self.env, expense.date), name=meals[0].name))
            elif allowance and expense.product_id in reals:
                if expense._igd_same_day(allowance, ('submitted', 'approved')):
                    raise UserError(_(
                        "A meal allowance is submitted or approved on %s: refuse it before this meal claimed at "
                        "actual cost.", format_date(self.env, expense.date)))

    def _igd_not_reinvoiced(self):
        """Une IGD (barème Urssaf) n'est jamais refacturée : « Non » plutôt que « À décider ».

        Sans cela, l'approbation des frais reste bloquée sur un choix que personne n'a à faire. Le
        choix reste libre ensuite : seul « À décider » est remplacé, à la création ou au changement
        d'article. Sans expense_scan, la dépense n'a pas ce choix.
        """
        if 'reinvoice_mode' not in self._fields:
            return
        undecided = self.sudo().filtered(lambda e: e.reinvoice_mode == 'todo' and e.product_id.igd_category)
        undecided.write({'reinvoice_mode': 'none'})


class HrLeave(models.Model):
    """Des journées de mission retirées après la génération : les IGD du mois encore en
    brouillon ne correspondent plus à rien et sont retirées ; la génération les refait."""
    _inherit = 'hr.leave'

    IGD_DAY_FIELDS = (
        'request_date_from', 'request_date_to', 'date_from', 'date_to', 'request_hour_from',
        'request_hour_to', 'request_duration', 'mission_duration',
        'project_id', 'employee_id', 'state', 'active')

    def _igd_months(self):
        """(salarié, mission, mois) touchés par ces saisies, pour les missions à IGD."""
        keys = set()
        for leave in self.sudo():
            project = leave.project_id
            if not (project and project.igd_monthly_budget and leave.employee_id
                    and leave.request_date_from and leave.request_date_to):
                continue
            month = leave.request_date_from.replace(day=1)
            while month <= leave.request_date_to:
                keys.add((leave.employee_id.id, project.id, month))
                month = fields.Date.add(month, months=1)
        return keys

    def _igd_presence(self, keys):
        """Jours de présence de chaque (salarié, mission, mois), d'après les saisies actuelles."""
        Report = self.env['mission.activity.report'].sudo()
        Project = self.env['project.project'].sudo()
        reports, presence = {}, {}
        for employee_id, project_id, month in keys:
            if (employee_id, month) not in reports:
                report = Report.new({'employee_id': employee_id, 'date_from': month})
                reports[(employee_id, month)] = (report, report._compute_report_data())
            report, data = reports[(employee_id, month)]
            presence[(employee_id, project_id, month)] = set(
                report._igd_presence_days(data, Project.browse(project_id)))
        return presence

    def _igd_drop_drafts(self, keys, before):
        after = self._igd_presence(keys)
        Expense = self.env['hr.expense'].sudo()
        for key in keys:
            if not before.get(key, set()) - after[key]:
                continue  # aucune journée retirée
            employee_id, project_id, month = key
            Expense.search([
                ('employee_id', '=', employee_id), ('project_id', '=', project_id),
                ('igd_generated', '=', True), ('state', '=', 'draft'),
                ('date', '>=', month), ('date', '<=', fields.Date.end_of(month, 'month'))]).unlink()

    def write(self, vals):
        if self.env.context.get('igd_watch') or not any(name in vals for name in self.IGD_DAY_FIELDS):
            return super().write(vals)
        keys = self._igd_months()
        before = self._igd_presence(keys)
        result = super(HrLeave, self.with_context(igd_watch=True)).write(vals)
        keys |= self._igd_months()
        self._igd_drop_drafts(keys, before)
        return result

    def unlink(self):
        if self.env.context.get('igd_watch'):
            return super().unlink()
        keys = self._igd_months()
        before = self._igd_presence(keys)
        result = super(HrLeave, self.with_context(igd_watch=True)).unlink()
        self.env['hr.leave']._igd_drop_drafts(keys, before)
        return result


class ProductProduct(models.Model):
    _inherit = 'product.product'

    igd_category = fields.Boolean(
        string="IGD category", compute='_compute_igd_category', search='_search_igd_category')

    @api.model
    def _igd_product_ids(self):
        companies = self.env['res.company'].sudo().search([])
        return (companies.igd_lodging_product_id | companies.igd_meal_product_id
                | companies.igd_expat_product_id).ids

    def _compute_igd_category(self):
        ids = set(self._igd_product_ids())
        for product in self:
            product.igd_category = product.id in ids

    @api.model
    def _search_igd_category(self, operator, value):
        """Booléen cherché par '=', '!=', 'in' ou 'not in' : Odoo 19 réécrit « = True » en 'in'."""
        if operator not in ('=', '!=', 'in', 'not in'):
            raise NotImplementedError(operator)
        values = {bool(v) for v in (value if isinstance(value, (list, tuple, set)) else [value])}
        wanted = values if operator in ('=', 'in') else {True, False} - values
        if wanted == {True, False}:
            return [(1, '=', 1)]
        if not wanted:
            return [(0, '=', 1)]
        return [('id', 'in' if True in wanted else 'not in', self._igd_product_ids())]


class MissionIgdWizard(models.TransientModel):
    _name = 'mission.igd.wizard'
    # hr.mixin : sans lui, un salarié sans droit RH ne peut pas poser un many2many vers hr.employee.
    _inherit = ['hr.mixin']
    _description = "Generation of the month's IGD"

    state = fields.Selection([('choose', "Choice"), ('done', "Result")], default='choose')
    employee_ids = fields.Many2many(
        'hr.employee', string="Employees",
        default=lambda self: self.env.user.employee_id,
        help="An employee generates their own; an expenses manager can choose their team.")
    report_month = fields.Selection(
        selection=lambda self: self.env['mission.activity.report']._selection_report_month(),
        string="Month", required=True, default=lambda self: str(fields.Date.context_today(self).month))
    report_year = fields.Selection(
        selection=lambda self: self.env['mission.activity.report']._selection_report_year(),
        string="Year", required=True, default=lambda self: str(fields.Date.context_today(self).year))
    result = fields.Html(readonly=True, sanitize=False)
    created_expense_ids = fields.Many2many(
        'hr.expense', 'mission_igd_wizard_expense_rel', 'wizard_id', 'expense_id')
    missing_employee_ids = fields.Many2many(
        'hr.employee', 'mission_igd_wizard_missing_rel', 'wizard_id', 'employee_id')

    def _igd_allowed_employees(self, employees):
        """Parmi ces salariés, ceux pour qui l'utilisateur peut générer des IGD.

        Les responsables des dépenses gardent tout ; un approbateur d'équipe est
        limité au domaine de la règle d'Odoo sur les dépenses (ir_rule_hr_expense_approver) :
        lui-même, ses subordonnés, les salariés de ses départements et ceux dont il est
        l'approbateur des dépenses ; les autres ne génèrent que les leurs.
        """
        user = self.env.user
        if user.has_group('hr_expense.group_hr_expense_user') or user.has_group(IGD_GROUP):
            return employees
        # sudo : un salarié ne lit pas toutes les fiches ; la liste est celle de la règle ci-dessous.
        Employee = self.env['hr.employee'].sudo()
        own = Employee.search([('id', 'in', employees.ids), ('user_id', '=', user.id)])
        if not user.has_group('hr_expense.group_hr_expense_team_approver'):
            return own
        return own | Employee.search([
            ('id', 'in', employees.ids),
            '|', '|',
            ('id', 'child_of', user.employee_ids.ids),
            ('department_id.manager_id.user_id', '=', user.id),
            ('expense_manager_id', '=', user.id),
        ])

    def action_generate(self):
        """Crée les IGD du mois choisi pour les salariés choisis et en rend compte."""
        self.ensure_one()
        # Les salariés choisis, tous : Odoo 20 écarte à la lecture ceux que l'utilisateur ne peut pas lire,
        # et un étranger ne serait alors plus refusé.
        employees = self.env['hr.employee'].browse(self.sudo().employee_ids.ids) or self.env.user.employee_id
        refused = employees - self._igd_allowed_employees(employees)
        if refused:
            raise UserError(_(
                "You can only generate IGD for yourself, your subordinates, the employees of "
                "your departments or those whose expenses you approve. Not allowed: %s.",
                ", ".join(refused.sudo().mapped('name'))))
        day = date(int(self.report_year), int(self.report_month), 1)
        Report = self.env['mission.activity.report'].sudo()
        created = self.env['hr.expense']
        missing = self.env['hr.employee']
        lines = []
        for employee in employees:
            report = Report.search([('employee_id', '=', employee.id), ('date_from', '=', day)], limit=1) \
                or Report.create({'employee_id': employee.id, 'date_from': day})
            notes, summary = [], []
            created |= report._igd_generate(notes, summary)
            lines.extend(self._summary_line(employee, item) for item in summary)
            for kind, text in notes:
                lines.append(Markup("<b>%s</b> : %s") % (employee.name, text))
                if kind == 'entries':
                    missing |= employee
        if not lines:
            lines.append(escape(_("No mission has an average monthly IGD set.")))
        title = _("IGD created") if created else _("No IGD generated")
        body = Markup("<h4>%s</h4>%s") % (title, Markup().join(Markup("<p>%s</p>") % line for line in lines))
        if missing:
            body += Markup("<p>%s</p>") % _(
                "Enter days worked on a mission for which IGD are planned.")
        self.write({
            'state': 'done', 'result': body,
            'created_expense_ids': [(6, 0, created.ids)],
            'missing_employee_ids': [(6, 0, missing.ids)],
        })
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'views': [(False, 'form')], 'target': 'new',
            'name': _("Generate the IGD"),
        }

    def _summary_line(self, employee, item):
        """Ce qui est créé pour un salarié sur une mission ; le détail du montant prévu
        n'est donné qu'aux administrateurs."""
        money = lambda amount: format_amount(self.env, amount, item['currency'])  # noqa: E731
        text = _("%(employee)s, %(project)s: %(lodging)s lodging IGD and %(meals)s meal IGD "
                 "created, %(total)s in all.",
                 employee=employee.name, project=item['project'].name, lodging=item['lodging'],
                 meals=item['meals'], total=money(item['total']))
        if not self.env.user.has_group(IGD_GROUP):
            return escape(text)
        # Le détail d'une seule phrase : la somme créée se décompose en la part du
        # mois et ce qui vient des mois précédents.
        details = [_("%s for the month", money(item['month']))]
        if not float_is_zero(item['catchup'], precision_digits=2):
            details.append(_("%s of catch-up from the previous months", money(item['catchup'])))
        if not float_is_zero(item['surplus'], precision_digits=2):
            details.append(_("%s of surplus from the previous months deducted", money(item['surplus'])))
        if not float_is_zero(item.get('adjust') or 0.0, precision_digits=2):
            details.append(_("%s of quota adjustment", money(item['adjust'])))
        text += " " + _("In detail: %s.", ", ".join(details))
        if not float_is_zero(item['left'], precision_digits=2):
            text += " " + _("%s left to share among the following entries.", money(item['left']))
        return escape(text)

    def action_open_expenses(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'hr.expense',
            'name': _("IGD created"),
            'view_mode': 'list,form',
            'views': [(False, 'list'), (False, 'form')],
            'domain': [('id', 'in', self.created_expense_ids.ids)],
            'target': 'current',
        }

    def action_open_entries(self):
        """La saisie des temps du salarié, en vue mensuelle sur le mois visé."""
        self.ensure_one()
        employee = self.missing_employee_ids[:1] or self.employee_ids[:1] or self.env.user.employee_id
        day = date(int(self.report_year), int(self.report_month), 1)
        Actions = self.env['ir.actions.actions']
        own = employee.user_id == self.env.user
        action = Actions._for_xml_id('hr_holidays.hr_leave_action_new_request' if own
                                     else 'hr_holidays.hr_leave_action_action_approve_department')
        context = safe_eval(action.get('context') or '{}', {'uid': self.env.uid})
        for name in ('search_default_year', 'search_default_current_year'):
            context.pop(name, None)
        context.update({'initial_date': "%s 00:00:00" % day, 'mission_scale': 'month'})
        if not own:
            context['search_default_employee_id'] = employee.id
            views = action.get('views') or []
            action['views'] = [v for v in views if v[1] == 'calendar'] + [v for v in views if v[1] != 'calendar']
        action['context'] = context
        return action


class MissionActivityReport(models.Model):
    _inherit = 'mission.activity.report'

    def _igd_products(self):
        company = self.employee_id.company_id or self.env.company
        lodging, meal = company.igd_lodging_product_id, company.igd_meal_product_id
        if not lodging and not meal:
            raise UserError(_(
                "Choose the lodging and meal IGD categories on the company (Settings > Activity)."))
        return company, lodging, meal

    def _igd_presence_days(self, data, project):
        """Jours du mois où le salarié est sur cette mission."""
        days = []
        for line in data.get('missions', []):
            if line.get('project_id') != project.id:
                continue
            for day, value in zip(data.get('days', []), line.get('values', [])):
                if value:
                    days.append(fields.Date.to_date(day['date']))
        return sorted(set(days))

    def _igd_basis_days(self, data, days, basis):
        """Jours du mois recevant une IGD, selon la base choisie sur la mission.

        Les journées saisies sur la mission, ou, en calendaire, tous les jours
        du mois entre la première et la dernière d'entre elles : l'indemnité
        court aussi les week-ends, les jours fériés et les congés pris au
        milieu de la mission.
        """
        if basis != 'calendar' or not days:
            return days
        return [day for day in (fields.Date.to_date(item['date']) for item in data.get('days', []))
                if days[0] <= day <= days[-1]]

    def _igd_adjustment(self, project, previous_only=False):
        """Cumul des ajustements de quota du salarié sur cette mission, jusqu'à ce mois inclus.

        ``previous_only`` s'arrête au mois précédent : ce que les mois passés
        donnaient droit, pour distinguer un rattrapage d'un excédent.

        Cumulé et non pris mois par mois : ajouté au seul mois visé, ce qu'il fait
        verser en plus serait repris le mois suivant comme une avance de frais.
        """
        domain = [('project_id', '=', project.id), ('employee_id', '=', self.employee_id.id),
                  ('month', '<' if previous_only else '<=', self.date_from)]
        if project.igd_start:
            domain.append(('month', '>=', project.igd_start.replace(day=1)))
        return sum(self.env['mission.igd.adjustment'].sudo().search(domain).mapped('amount'))

    def _igd_months_with_presence(self, project):
        """Mois à compter jusqu'à celui du rapport : celui-ci, et les mois précédents où il y
        avait de la présence sur la mission et déjà des IGD saisies.

        Un mois sans aucune IGD n'est pas à rattraper : le rattrapage ne reprend que
        ce qu'un mois commencé a laissé en dessous du montant prévu. Le rapport d'un mois
        sans rapport enregistré est calculé à la volée, sans être créé.
        """
        last = self.date_from.replace(day=1)
        first = project.igd_start.replace(day=1) if project.igd_start else date(1900, 1, 1)
        recorded = self.env['hr.expense'].sudo().search([
            ('employee_id', '=', self.employee_id.id), ('project_id', '=', project.id),
            ('product_id', 'in', self.env['product.product']._igd_product_ids()),
            ('state', '!=', 'refused'), ('date', '>=', first), ('date', '<', last)])
        months = sorted({day.replace(day=1) for day in recorded.mapped('date')} | {last})
        count = 0
        for month in months:
            report = self if month == last else self._igd_report_of(self.employee_id, month)
            if report._igd_has_presence(project):
                count += 1
        return count

    @api.model
    def _igd_report_of(self, employee, month):
        """Le rapport du mois s'il est enregistré, sinon calculé à la volée sans être créé."""
        return self.search([('employee_id', '=', employee.id), ('date_from', '=', month)], limit=1) \
            or self.new({'employee_id': employee.id, 'date_from': month})

    def _igd_has_presence(self, project):
        return bool(self._igd_presence_days(self._get_report_data(), project))

    def _igd_generate(self, notes=None, summary=None):
        """Crée les IGD du mois.

        ``notes`` reçoit les raisons de ce qui n'est pas créé, sous la forme
        (nature, texte) ; la nature « entries » signale des journées à saisir.
        ``summary`` reçoit, par mission, ce qui a été créé et la répartition du montant.
        """
        self.ensure_one()
        notes = [] if notes is None else notes
        summary = [] if summary is None else summary
        company, lodging, meal = self._igd_products()
        data = self._get_report_data()
        Expense = self.env['hr.expense']
        created = Expense
        project_ids = {line.get('project_id') for line in data.get('missions', []) if line.get('project_id')}
        if not project_ids:
            notes.append(('entries', _("no mission day entered this month.")))
        for project in self.env['project.project'].browse(sorted(project_ids)):
            if not project.igd_monthly_budget:
                continue
            days = self._igd_presence_days(data, project)
            if not days:
                notes.append(('entries', _("no day of presence on \"%s\" this month.", project.name)))
                continue  # mois complet d'absence : pas d'IGD
            igd_products = (lodging | meal).ids
            base = [('employee_id', '=', self.employee_id.id), ('project_id', '=', project.id),
                    ('product_id', 'in', igd_products), ('state', '!=', 'refused')]
            # Les IGD créées ici et encore en brouillon sont refaites.
            Expense.search(base + [('date', '>=', self.date_from), ('date', '<=', self.date_to),
                                   ('igd_generated', '=', True), ('state', '=', 'draft')]).unlink()
            since = [('date', '>=', project.igd_start.replace(day=1))] if project.igd_start else []
            before = sum(Expense.search(base + since + [('date', '<', self.date_from)]).mapped('total_amount'))
            month = Expense.search(base + [('date', '>=', self.date_from), ('date', '<=', self.date_to)])
            months = self._igd_months_with_presence(project)
            self.env['mission.igd.position']._igd_keep(project, self.employee_id, self.date_from.replace(day=1), months)
            adjust = self._igd_adjustment(project)
            target = project.igd_monthly_budget * months - before + adjust
            left = target - sum(month.mapped('total_amount'))
            if float_compare(left, 0.0, precision_digits=2) <= 0:
                notes.append(('info', _("the planned amount for \"%s\" is already reached.", project.name)))
            taken = {(e.product_id.id, e.date) for e in month}
            real_meals = set(Expense.search([
                ('employee_id', '=', self.employee_id.id),
                ('product_id', 'in', company.igd_real_meal_product_ids.ids),
                ('date', '>=', self.date_from), ('date', '<=', self.date_to),
                ('state', '!=', 'refused')]).mapped('date')) if company.igd_real_meal_product_ids else set()

            made = Expense
            # Chaque indemnité suit la base choisie sur la mission.
            for product, product_days, allowed in (
                    (lodging, self._igd_basis_days(data, days, project.igd_lodging_basis),
                     lambda d: True),
                    (meal, self._igd_basis_days(data, days, project.igd_meal_basis),
                     lambda d: d not in real_meals)):
                if not product:
                    continue
                amount = product.standard_price
                if not amount:
                    continue
                for day in product_days:
                    # Approcher au mieux : une IGD de plus tant qu'il reste au moins la moitié de son montant.
                    if float_compare(left, amount / 2, precision_digits=2) < 0:
                        break
                    if (product.id, day) in taken or not allowed(day):
                        continue
                    expense = Expense.create({
                        'name': product.name,
                        'employee_id': self.employee_id.id,
                        'product_id': product.id,
                        'date': day,
                        'quantity': 1,
                        'project_id': project.id,
                        'company_id': (self.employee_id.company_id or company).id,
                        'igd_generated': True,
                        # A flat allowance: no receipt, hence no tax to recover, whatever the
                        # category carries by default.
                        'tax_ids': [(5, 0, 0)],
                    })
                    made |= expense
                    taken.add((product.id, day))
                    left -= expense.total_amount
            created |= made
            if made:
                total = sum(made.mapped('total_amount'))
                month_total = total + sum(month.mapped('total_amount'))
                budget = project.igd_monthly_budget
                # Ce à quoi les mois précédents donnaient droit : leur quota et les
                # ajustements qui les visent. Sans eux, une IGD versée un mois qui ne
                # compte pour aucun quota - un mois sans journée saisie - passait pour
                # une avance, alors que l'ajustement vient justement d'y donner droit.
                earned = budget * (months - 1) + self._igd_adjustment(project, previous_only=True)
                # Rattrapage : ce qui dépasse le mois, dans la limite de ce qui manquait avant lui.
                gap = max(earned - before, 0.0)
                catchup = min(max(month_total - budget, 0.0), gap)
                # Excédent : ce qui a été versé en trop avant ce mois, retranché de celui-ci.
                surplus = max(before - earned, 0.0)
                summary.append({
                    'project': project,
                    'currency': project.igd_currency_id,
                    'adjust': adjust,
                    'lodging': len(made.filtered(lambda e: e.product_id == lodging)),
                    'meals': len(made.filtered(lambda e: e.product_id == meal)),
                    'total': total,
                    'month': month_total - catchup,
                    'catchup': catchup,
                    'surplus': surplus,
                    'left': max(float_round(left, precision_digits=2), 0.0),
                })
        return created
