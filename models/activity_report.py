# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Monthly activity reports.

One report per employee and month. It is computed from the entries of the
month: missions (hr.leave with a project) on one side, time off on the
other, day by day, against the employee's working days and the public
holidays. The employee submits it, a manager validates it; a validated
report keeps the figures it was validated with.

Two renderings share the same data: the internal report (missions and time
off) and the client report (the missions of one client only).
"""
import calendar
import secrets
from datetime import date, datetime, time, timedelta

import pytz
from babel.dates import format_date as babel_format_date

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import format_date
from odoo.tools.intervals import Intervals
from odoo.tools.misc import babel_locale_parse, formatLang, get_lang

from .public_holiday_wizard import mission_timezone
from .work_time import hours_by_day, work_intervals

#: Jeton posé dans le contexte par les écritures internes du module (circuit de
#: validation, dates des affaires). Tiré au chargement et jamais envoyé au
#: client : un drapeau booléen, lui, peut être posé par n'importe quel appel RPC.
INTERNAL = secrets.token_hex(8)
INTERNAL_KEY = 'mission_report_internal'

#: Champs du circuit de validation : seuls les boutons les modifient.
WORKFLOW_FIELDS = ('state', 'snapshot', 'submit_date', 'submitted_by_id',
                   'validate_date', 'validated_by_id')


class MissionActivityReportValidation(models.TransientModel):
    _name = 'mission.activity.report.validation'
    _description = "Validation of an incomplete month"

    report_id = fields.Many2one('mission.activity.report', required=True, ondelete='cascade')
    message = fields.Text(compute='_compute_message')

    @api.depends('report_id')
    def _compute_message(self):
        for wizard in self:
            report = wizard.report_id
            if not report:
                wizard.message = False
                continue
            days = report._missing_day_labels()
            lines = [_("Incomplete working days of %(month)s, without enough mission or time off: "
                       "%(count)s (%(days)s).", count=len(days), month=report.month_label, days=", ".join(days))]
            pending = self.env['hr.leave'].sudo().search_count([
                ('employee_id', '=', report.employee_id.id), ('project_id', '=', False),
                ('state', 'in', ('confirm', 'validate1')),
                ('request_date_from', '<=', report.date_to), ('request_date_to', '>=', report.date_from)])
            if pending:
                lines.append(_("%s time off request(s) of the month wait for approval: they are not counted.",
                               pending))
            lines.append(_("A month validated incomplete is invoiced incomplete."))
            wizard.message = "\n".join(lines)

    def action_confirm(self):
        self.ensure_one()
        self.report_id.action_validate()
        return {'type': 'ir.actions.act_window_close'}


class MissionActivityReportNote(models.Model):
    _name = 'mission.activity.report.note'
    _description = "Information carried on a day of a report"
    _order = 'date, id'

    report_id = fields.Many2one(
        'mission.activity.report', required=True, ondelete='cascade', index=True)
    date = fields.Date(string="Day", required=True)
    note = fields.Char(string="Information", required=True, translate=False)

    @api.constrains('date', 'report_id')
    def _check_date_in_month(self):
        for note in self:
            report = note.report_id
            if report.date_from and not (report.date_from <= note.date <= report.date_to):
                raise ValidationError(_(
                    "%(date)s is not part of the month of the report (%(month)s).",
                    date=format_date(self.env, note.date), month=report.month_label))


class MissionActivityReport(models.Model):
    _name = 'mission.activity.report'
    _description = "Monthly activity report"
    _inherit = ['mail.thread']
    _order = 'date_from desc, employee_id'
    _rec_name = 'name'

    name = fields.Char(compute='_compute_name', store=True)
    employee_id = fields.Many2one(
        'hr.employee', string="Employee", required=True, index=True, tracking=True,
        default=lambda self: self.env.user.employee_id)
    user_id = fields.Many2one(related='employee_id.user_id', store=True)
    company_id = fields.Many2one(related='employee_id.company_id', store=True)
    date_from = fields.Date(
        string="Month", required=True, index=True,
        default=lambda self: self._default_month(),
        help="Any day of the month: the report covers the whole month.")
    date_to = fields.Date(compute='_compute_date_to', store=True)
    # Month and year chosen from lists rather than a day in a calendar.
    report_month = fields.Selection(
        selection='_selection_report_month', string="Month of the report",
        compute='_compute_report_month', inverse='_inverse_report_month')
    report_year = fields.Selection(
        selection='_selection_report_year', string="Year",
        compute='_compute_report_month', inverse='_inverse_report_month')
    # Libellé distinct de celui de date_from : deux champs d'un même modèle qui
    # portent le même libellé, et Odoo le signale à chaque mise à jour.
    month_label = fields.Char(string="Period", compute='_compute_report_month')
    state = fields.Selection([
        ('draft', "Draft"),
        ('submitted', "Submitted"),
        ('validated', "Validated"),
    ], string="Status", default='draft', required=True, tracking=True, copy=False)
    submit_date = fields.Date(string="Submitted on", readonly=True, copy=False)
    submitted_by_id = fields.Many2one('res.users', string="Submitted by", readonly=True, copy=False)
    validate_date = fields.Date(string="Validated on", readonly=True, copy=False)
    validated_by_id = fields.Many2one('res.users', string="Validated by", readonly=True, copy=False)
    # Figures at validation time: later changes to the entries do not alter
    # a validated report.
    snapshot = fields.Json(readonly=True, copy=False)

    potential_days = fields.Float(string="Working days", compute='_compute_totals')
    mission_days = fields.Float(string="Mission days", compute='_compute_totals')
    # Missions facturées à l'heure : leurs heures, jamais ajoutées aux jours.
    potential_hours = fields.Float(string="Working hours", compute='_compute_totals')
    mission_hours = fields.Float(string="Mission hours", compute='_compute_totals')
    absence_days = fields.Float(string="Time off days", compute='_compute_totals')
    # Jours ouvrés sans mission ni congé : un mois validé ainsi est facturé incomplet. Pas d'alerte
    # pour une mission à l'heure (ses heures ne se comparent pas aux jours).
    missing_days = fields.Float(string="Days without entry", compute='_compute_totals')
    preview_html = fields.Html(compute='_compute_preview_html', sanitize=False)
    can_validate = fields.Boolean(compute='_compute_user_rights')
    can_reset = fields.Boolean(compute='_compute_user_rights')
    note_ids = fields.One2many(
        'mission.activity.report.note', 'report_id', string="Information per day",
        help="Free text carried on a day of the month, shown under the table, day by day.")
    comment = fields.Text(
        string="Comment", help="Free text printed under the table of the report.")

    _employee_month_unique = models.Constraint(
        'UNIQUE(employee_id, date_from)',
        "An employee has a single activity report per month.",
    )

    @api.model
    def _next_free_month(self, employee, month):
        """The first month from ``month`` on without a report of the employee."""
        if employee:
            taken = set(self.sudo().search(
                [('employee_id', '=', employee.id), ('date_from', '>=', month)]).mapped('date_from'))
            while month in taken:
                month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        return month

    @api.model
    def _default_month(self):
        employee = self.env['hr.employee'].browse(
            self.env.context.get('default_employee_id') or self.env.user.employee_id.id)
        return self._next_free_month(employee, fields.Date.context_today(self).replace(day=1))

    @api.onchange('employee_id')
    def _onchange_employee_id_month(self):
        if not self._origin and self.employee_id and self.date_from:
            self.date_from = self._next_free_month(self.employee_id, self.date_from.replace(day=1))

    @api.model
    def _closest_year(self, month, today):
        """The year that puts ``month`` closest to today, the past one when both are as close."""
        return min((today.year - 1, today.year, today.year + 1),
                   key=lambda year: (abs((year - today.year) * 12 + month - today.month), year))

    @api.onchange('report_month')
    def _onchange_report_month_year(self):
        # The year proposed is that of the first free month: in December it is the next one, and kept for
        # October it would name a month to come. A year the user chose (other than the date's) stays.
        if self._origin or not (self.report_month and self.report_year and self.date_from) \
                or int(self.report_year) != self.date_from.year:
            return
        month = int(self.report_month)
        if month == self.date_from.month:
            return
        year = self._closest_year(month, fields.Date.context_today(self))
        self.date_from = date(year, month, 1)
        self.report_year = str(year)

    @api.depends('employee_id', 'state')
    @api.depends_context('uid')
    def _compute_user_rights(self):
        for report in self:
            manager = bool(report.employee_id) and report._can_validate()
            report.can_validate = manager
            report.can_reset = manager or report._can_take_back()

    def _can_take_back(self):
        """An employee takes their own submitted report back to correct it; not a validated one."""
        self.ensure_one()
        return self.state == 'submitted' and self.employee_id.sudo().user_id == self.env.user

    @api.model
    def _selection_report_month(self):
        lang = babel_locale_parse(get_lang(self.env).code)
        return [(str(month), babel_format_date(date(2000, month, 1), 'MMMM', locale=lang).capitalize())
                for month in range(1, 13)]

    @api.model
    def _selection_report_year(self):
        return [(str(year), str(year)) for year in range(2024, 2041)]

    @api.depends('date_from')
    @api.depends_context('lang')
    def _compute_report_month(self):
        lang = babel_locale_parse(get_lang(self.env).code)
        for report in self:
            day = report.date_from
            report.report_month = str(day.month) if day else False
            report.report_year = str(day.year) if day else False
            report.month_label = babel_format_date(day, 'MMMM yyyy', locale=lang).capitalize() if day else ''

    def _inverse_report_month(self):
        for report in self:
            if report.report_month and report.report_year:
                report.date_from = date(int(report.report_year), int(report.report_month), 1)

    @api.depends('employee_id', 'date_from')
    def _compute_name(self):
        for report in self:
            if report.employee_id and report.date_from:
                report.name = "%s - %s" % (report.employee_id.name,
                                           report.date_from.strftime('%Y-%m'))
            else:
                report.name = _("New activity report")

    @api.depends('date_from')
    def _compute_date_to(self):
        for report in self:
            if report.date_from:
                last = calendar.monthrange(report.date_from.year, report.date_from.month)[1]
                report.date_to = report.date_from.replace(day=last)
            else:
                report.date_to = False

    # Les dépendances font recalculer l'aperçu et les totaux dans le formulaire,
    # avant d'enregistrer : sans elles, le salarié et le mois choisis ne
    # changeaient rien à l'écran tant que le compte rendu n'était pas sauvegardé.
    @api.depends('employee_id', 'date_from', 'state', 'snapshot')
    def _compute_totals(self):
        for report in self:
            if not (report.employee_id and report.date_from):
                report.potential_days = report.mission_days = report.absence_days = 0.0
                report.potential_hours = report.mission_hours = report.missing_days = 0.0
                continue
            data = report._get_report_data()
            report.potential_days = data['potential_days']
            report.mission_days = data['mission_total']
            report.absence_days = data['absence_total']
            report.potential_hours = data['potential_hours'] or 0.0
            report.mission_hours = data['mission_hours_total']
            report.missing_days = report._missing_days(data)

    @api.model
    def _missing_days(self, data):
        """Working days without entry, day by day. A day with hours of a mission billed per hour counts as
        entered (hours cannot be compared with days); the other days of the month are still checked."""
        hours = data.get('mission_hour_totals') or []
        missing = 0.0
        for index, value in enumerate(data.get('totals') or []):
            if value is None or data['days'][index]['holiday'] or data['days'][index]['weekend']:
                continue
            if index < len(hours) and hours[index]:
                continue
            missing += max(0.0, 1.0 - value)
        return round(missing, 2)

    @api.depends('employee_id', 'date_from', 'state', 'snapshot', 'comment',
                 'note_ids.date', 'note_ids.note')
    @api.depends_context('lang')
    def _compute_preview_html(self):
        for report in self:
            if not (report.employee_id and report.date_from):
                report.preview_html = False
                continue
            data = report._get_render_data()
            data['missing_amounts'] = report._missing_day_amounts(data)
            report.preview_html = self.env['ir.qweb']._render(
                'mission_report.activity_report_grid',
                {'data': data, 'lines': 'all', 'preview': True,
                 'format_days': report._format_days})

    def _creation_message(self):
        # The native one is "<model description> created", with no agreement
        # in French.
        self.ensure_one()
        return _("Activity report created")

    # ------------------------------------------------------------------
    # The month is always stored as its first day.
    # ------------------------------------------------------------------

    def _is_internal(self):
        """Écriture faite par le module lui-même, jamais par un appel du client."""
        return self.env.context.get(INTERNAL_KEY) == INTERNAL

    @api.model_create_multi
    def create(self, vals_list):
        internal = self._is_internal()
        for vals in vals_list:
            if not internal:
                # With the defaults (context, user defaults): they are stored as the values are.
                full = self._add_missing_default_values(dict(vals))
                if full.get('state', 'draft') != 'draft' or any(
                        full.get(name) for name in WORKFLOW_FIELDS if name != 'state'):
                    raise UserError(_("A report is created as a draft: use the Submit and Validate buttons."))
                if full.get('date_from'):
                    vals['date_from'] = full['date_from']
            if vals.get('date_from'):
                vals['date_from'] = fields.Date.to_date(vals['date_from']).replace(day=1)
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('date_from'):
            vals['date_from'] = fields.Date.to_date(vals['date_from']).replace(day=1)
        if set(WORKFLOW_FIELDS) & set(vals) and not self._is_internal():
            raise UserError(_("Use the Submit, Validate and Reset buttons to change the status."))
        if {'employee_id', 'date_from'} & set(vals) and self.filtered(lambda r: r.state != 'draft'):
            raise UserError(_("Reset the report to draft before changing its employee or month."))
        if 'employee_id' in vals and not self.env.su and any(
                report.employee_id.id != vals['employee_id'] and not report._can_validate() for report in self):
            raise AccessError(_("Only a manager can give a report to another employee."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_drafts(self):
        if self.filtered(lambda report: report.state != 'draft'):
            raise UserError(_("Only draft activity reports can be deleted."))

    # ------------------------------------------------------------------
    # Workflow
    # ------------------------------------------------------------------

    def _can_validate(self):
        """HR officers, and the employee's time off approver or manager."""
        self.ensure_one()
        user = self.env.user
        if user.has_group('hr_holidays.group_hr_holidays_user'):
            return True
        # sudo: approver and manager are not readable by every employee.
        employee = self.employee_id.sudo()
        return user in (employee.leave_manager_id | employee.parent_id.user_id)

    def _workflow_write(self, vals):
        return self.with_context(**{INTERNAL_KEY: INTERNAL}).write(vals)

    def action_submit(self):
        for report in self:
            if report.state != 'draft':
                raise UserError(_("Only a draft report can be submitted."))
            if report.employee_id.sudo().user_id != self.env.user and not report._can_validate():
                raise AccessError(_("Only %s or a manager can submit this report.",
                                    report.employee_id.name))
            report._workflow_write({
                'state': 'submitted',
                'submit_date': fields.Date.context_today(report),
                'submitted_by_id': self.env.user.id,
            })
        return True

    def action_validate(self):
        for report in self:
            if report.state != 'submitted':
                raise UserError(_("Only a submitted report can be validated."))
            if not report._can_validate():
                raise AccessError(_("You are not allowed to validate the report of %s.",
                                    report.employee_id.name))
            report._workflow_write({
                'state': 'validated',
                'validate_date': fields.Date.context_today(report),
                'validated_by_id': self.env.user.id,
                'snapshot': report._compute_report_data(),
            })
        return True

    def _missing_day_labels(self):
        """The days counted in "Days without entry", as "3" or "3 (0.5)" for a part of a day."""
        self.ensure_one()
        data = self._get_report_data()
        return [str(data['days'][index]['day']) if missing >= 1
                else "%s (%s)" % (data['days'][index]['day'], self._format_days(missing))
                for index, missing in self._missing_day_amounts(data).items()]

    @api.model
    def _missing_day_amounts(self, data):
        """{index of the day: part of the day without entry}, for the working days not fully entered."""
        hours = data.get('mission_hour_totals') or []
        amounts = {}
        for index, value in enumerate(data.get('totals') or []):
            day = data['days'][index]
            if value is None or day['holiday'] or day['weekend'] or (index < len(hours) and hours[index]):
                continue
            missing = round(1.0 - value, 2)
            if missing > 0:
                amounts[index] = missing
        return amounts

    def action_validate_checked(self):
        """Button "Validate": one confirmation that names the days without entry, none when there are none."""
        self.ensure_one()
        if self.state != 'submitted' or not self._can_validate() or not self._missing_day_labels():
            return self.action_validate()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Validate an incomplete month"),
            'res_model': 'mission.activity.report.validation',
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'new',
            'context': {'default_report_id': self.id},
        }

    def action_reset_to_draft(self):
        """Back to draft: a refused submission, or a validated report to redo."""
        for report in self:
            if report.state == 'draft':
                continue
            if not (report._can_validate() or report._can_take_back()):
                raise AccessError(_("You are not allowed to reset the report of %s.",
                                    report.employee_id.name))
            report._workflow_write({
                'state': 'draft',
                'submit_date': False,
                'submitted_by_id': False,
                'validate_date': False,
                'validated_by_id': False,
                'snapshot': False,
            })
        return True

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------

    def _get_report_data(self):
        """The month's figures: frozen once validated, computed otherwise."""
        self.ensure_one()
        if self.state == 'validated' and self.snapshot:
            return self._with_units(self.snapshot)
        return self._compute_report_data()

    @api.model
    def _with_units(self, data):
        """Un compte rendu validé avant la facturation à l'heure : tout y est en jours."""
        if 'mission_hours_total' in data and all('unit' in line for line in data.get('missions', [])):
            return data
        data = dict(data)
        data['missions'] = [dict(line, unit=line.get('unit', 'day')) for line in data.get('missions', [])]
        data.setdefault('mission_hours_total', 0.0)
        data.setdefault('mission_hour_totals', [
            None if day['weekend'] or day['holiday'] else 0.0 for day in data.get('days', [])])
        # Inconnues à la validation : non affichées.
        data.setdefault('potential_hours', None)
        return data

    def _compute_report_data(self):
        """Day-by-day figures of the month, JSON-serialisable.

        Every value is a number of days. A day holds a value only if it is
        a working day of the employee (neither a weekend nor a public
        holiday); other days stay empty.

        Une mission facturée à l'heure compte des heures : chaque ligne porte
        son unité (« day » ou « hour »), celle de l'affaire de la mission à la
        date du jour. Une mission qui change d'unité dans le mois a une ligne
        par unité ; jours et heures ont des totaux séparés.
        """
        self.ensure_one()
        employee = self.employee_id.sudo()
        date_from, date_to = self.date_from.replace(day=1), self.date_to
        days = [date_from + timedelta(days=offset)
                for offset in range((date_to - date_from).days + 1)]
        working_weekdays = self._get_working_weekdays(employee)
        holidays = self._get_public_holidays(employee, date_from, date_to)

        entries = self.env['hr.leave'].sudo().search([
            ('employee_id', '=', employee.id),
            ('state', '=', 'validate'),
            ('request_date_from', '<=', date_to),
            ('request_date_to', '>=', date_from),
        ], order='request_date_from, id')

        def is_working(day):
            return day.weekday() in working_weekdays and day not in holidays

        # Heures de travail de chaque jour, selon le calendrier du salarié.
        work, _tz = work_intervals(self.env, employee, date_from, date_to)
        day_hours = hours_by_day(work)
        units = {}

        def unit_of(project, day):
            if (project.id, day) not in units:
                units[(project.id, day)] = project.sudo()._mission_billing_unit_on(day)
            return units[(project.id, day)]

        missions, absences = {}, {}
        absence_days = set()
        for entry in entries:
            if entry.request_unit_half:
                per_day = 0.5
            elif entry.request_unit_hours:
                per_day = entry.number_of_days
            else:
                per_day = 1.0
            entry_hours = None
            shares = None
            if entry.request_unit_hours and entry.request_date_from != entry.request_date_to:
                shares = self._hour_entry_days(employee, entry)
            day = max(entry.request_date_from, date_from)
            while day <= min(entry.request_date_to, date_to):
                # Des heures que la société compte toutes (hors horaire) valent aussi un samedi ou
                # un jour férié : sinon elles seraient saisies, puis jamais facturées.
                off_day = not is_working(day)
                if off_day and not (entry.project_id and entry._mission_counts_all_hours()):
                    day += timedelta(days=1)
                    continue
                if entry.project_id:
                    unit = unit_of(entry.project_id, day)
                    if off_day and unit != 'hour':
                        day += timedelta(days=1)
                        continue
                    value = per_day if shares is None else shares.get(day, 0.0)
                    if unit == 'hour':
                        if entry_hours is None:
                            entry_hours = entry._mission_hours_by_day()
                        value = entry_hours.get(day, 0.0)
                    line = missions.setdefault((entry.project_id.id, unit), {
                        'partner_id': entry.project_id.partner_id.id or False,
                        'partner': entry.project_id.partner_id.display_name or '',
                        'project_id': entry.project_id.id,
                        'project': entry.project_id.display_name,
                        'label': entry.project_id.partner_id.display_name or entry.project_id.display_name,
                        'unit': unit,
                        'values': {},
                    })
                else:
                    value = per_day if shares is None else shares.get(day, 0.0)
                    line = absences.setdefault(entry.work_entry_type_id.id, {
                        'leave_type_id': entry.work_entry_type_id.id,
                        'label': entry.work_entry_type_id.display_name,
                        'values': {},
                    })
                    absence_days.add(day)
                line['values'][day.day] = line['values'].get(day.day, 0.0) + value
                day += timedelta(days=1)

        def finish(line):
            # Four decimals per day: two would add up (7 h 20 is 7.3333 h); totals are rounded once.
            # Working days without an entry hold 0, as on a paper report.
            values = [round(line['values'].get(day.day, 0.0), 4)
                      if is_working(day) or line['values'].get(day.day) else None
                      for day in days]
            line['values'] = values
            line['total'] = round(sum(value for value in values if value), 2)
            return line

        def first_day(line):
            return next((index for index, value in enumerate(line['values']) if value), len(days))

        mission_lines = [finish(line) for line in missions.values()]
        # Une mission qui change d'unité dans le mois : ses deux lignes dans l'ordre des dates.
        mission_lines.sort(key=lambda line: (line['partner'].lower(), line['project'].lower(), first_day(line)))
        absence_lines = sorted((finish(line) for line in absences.values()),
                               key=lambda line: line['label'].lower())
        day_lines = [line for line in mission_lines if line['unit'] == 'day']
        hour_lines = [line for line in mission_lines if line['unit'] == 'hour']

        def column_sum(lines):
            return [round(sum(line['values'][index] or 0.0 for line in lines), 2) if is_working(day) else None
                    for index, day in enumerate(days)]

        return {
            'employee': employee.name,
            'company': employee.company_id.name,
            'date_from': fields.Date.to_string(date_from),
            'date_to': fields.Date.to_string(date_to),
            'days': [{
                'day': day.day,
                'date': fields.Date.to_string(day),
                'weekday': day.weekday(),
                'week': day.isocalendar()[1],
                'weekend': day.weekday() not in working_weekdays,
                'holiday': holidays.get(day, False),
                'absence': day in absence_days,
            } for day in days],
            'potential_days': float(sum(1 for day in days if is_working(day))),
            'potential_hours': round(sum(day_hours.get(day, 0.0) for day in days if is_working(day)), 2),
            'missions': mission_lines,
            'absences': absence_lines,
            # Jours : missions au jour et congés ; heures : missions à l'heure. Jamais additionnés.
            'mission_totals': column_sum(day_lines),
            'mission_hour_totals': column_sum(hour_lines),
            'totals': column_sum(day_lines + absence_lines),
            'mission_total': sum(line['total'] for line in day_lines),
            'mission_hours_total': round(sum(line['total'] for line in hour_lines), 2),
            'absence_total': sum(line['total'] for line in absence_lines),
        }

    def _hour_entry_days(self, employee, entry):
        """{date: days} of an entry in hours over several days: its number of days shared over its working
        days in proportion to the hours of each, instead of counted in full on every day."""
        work, tz = work_intervals(self.env, employee, entry.request_date_from, entry.request_date_to)
        if work is None or not (entry.date_from and entry.date_to):
            return None
        work = work & Intervals([(pytz.utc.localize(entry.date_from).astimezone(tz),
                                  pytz.utc.localize(entry.date_to).astimezone(tz),
                                  self.env['resource.calendar.attendance'])])
        hours = hours_by_day(work)
        total = sum(hours.values())
        if not total:
            return None
        return {day: entry.number_of_days * value / total for day, value in hours.items()}

    @api.model
    def _get_working_weekdays(self, employee):
        """Weekdays (0 = Monday) the employee's working schedule works."""
        calendar_ = employee.resource_calendar_id or employee.company_id.resource_calendar_id
        attendances = calendar_.attendance_ids.filtered(lambda att: not getattr(att, 'display_type', False)) \
            if calendar_ else False
        if not attendances:
            # Flexible hours or no schedule: Monday to Friday.
            return {0, 1, 2, 3, 4}
        return {int(att.dayofweek) for att in attendances}

    @api.model
    def _get_public_holidays(self, employee, date_from, date_to):
        """{date: name} of the public holidays over the period.

        Public holidays are resource.calendar.leaves without a resource,
        for the employee's company and schedule (or for all schedules),
        read in the schedule's timezone.
        """
        calendar_ = employee.resource_calendar_id or employee.company_id.resource_calendar_id
        tz = mission_timezone(employee.company_id, employee)
        start = tz.localize(datetime.combine(date_from, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end = tz.localize(datetime.combine(date_to, time.max)).astimezone(pytz.utc).replace(tzinfo=None)
        leaves = self.env['resource.calendar.leaves'].sudo().search([
            ('resource_id', '=', False),
            ('company_id', 'in', [employee.company_id.id, False]),
            ('calendar_id', 'in', [calendar_.id if calendar_ else False, False]),
            ('date_from', '<=', end),
            ('date_to', '>=', start),
        ])
        holidays = {}
        for leave in leaves:
            start = pytz.utc.localize(leave.date_from).astimezone(tz)
            stop = pytz.utc.localize(leave.date_to).astimezone(tz)
            # A whole day entered in another time zone (that of the company) overflows on the day before
            # or after: it is the day whose noon it covers. A part of a day keeps its dates.
            whole = leave.date_to - leave.date_from >= timedelta(hours=20)
            day = max(start.date(), date_from)
            while day <= min(stop.date(), date_to):
                if whole and not start <= tz.localize(datetime.combine(day, time(12))) <= stop:
                    day += timedelta(days=1)
                    continue
                holidays[day] = leave.name or _("Public holiday")
                day += timedelta(days=1)
        return holidays

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def _get_render_data(self, partner_id=None):
        """Report data plus labels in the current language.

        ``partner_id``: keep the missions of this client only (client report).
        """
        self.ensure_one()
        data = dict(self._get_report_data())
        locale = babel_locale_parse(get_lang(self.env).code)
        month = fields.Date.to_date(data['date_from'])
        data['month_label'] = babel_format_date(month, 'MMMM yyyy', locale=locale)
        weekday_labels = [babel_format_date(date(2024, 1, 1) + timedelta(days=index), 'EEEEE', locale=locale)
                          for index in range(7)]
        data['days'] = [dict(
            day, weekday_label=weekday_labels[day['weekday']],
            weekday_name=babel_format_date(fields.Date.to_date(day['date']), 'EEE', locale=locale))
            for day in data['days']]
        weeks = []
        for day in data['days']:
            if weeks and weeks[-1]['week'] == day['week']:
                weeks[-1]['span'] += 1
            else:
                weeks.append({'week': day['week'], 'span': 1})
        data['weeks'] = weeks
        data['status'] = self._get_status_label()
        data['unit_labels'] = {'day': _("days"), 'hour': _("hours")}
        if partner_id is not None:
            missions = [line for line in data['missions'] if line['partner_id'] == partner_id]
            data['missions'] = missions
            data['partner'] = missions[0]['partner'] if missions else ''

            def column_sum(lines):
                return [round(sum(line['values'][index] or 0.0 for line in lines), 2)
                        if day['holiday'] is False and not day['weekend'] else None
                        for index, day in enumerate(data['days'])]

            day_lines = [line for line in missions if line['unit'] == 'day']
            hour_lines = [line for line in missions if line['unit'] == 'hour']
            data['mission_totals'] = column_sum(day_lines)
            data['mission_hour_totals'] = column_sum(hour_lines)
            data['mission_total'] = sum(line['total'] for line in day_lines)
            data['mission_hours_total'] = round(sum(line['total'] for line in hour_lines), 2)
        data['has_hours'] = any(line['unit'] == 'hour' for line in data['missions'])
        # Informations et commentaire : du texte saisi, jamais figé par la
        # validation, qui ne gèle que les chiffres.
        notes = {}
        for note in self.note_ids.filtered(lambda n: n.date and n.note):
            notes.setdefault(note.date, []).append(note.note.strip())
        data['notes'] = [' '.join(notes.get(fields.Date.to_date(day['date']), []))
                         for day in data['days']]
        data['has_notes'] = any(data['notes'])
        data['comment'] = (self.comment or '').strip()
        return data

    def _get_status_label(self):
        self.ensure_one()
        if self.state == 'validated':
            return _("Validated on %s", format_date(self.env, self.validate_date))
        if self.state == 'submitted':
            return _("Submitted for validation on %s", format_date(self.env, self.submit_date))
        return _("Draft")

    def _get_client_partner_ids(self):
        """Clients of the report's missions, in report order (False: no client)."""
        self.ensure_one()
        partner_ids = []
        # Sent with an invoice, the report only shows the client of that invoice.
        only = self.env.context.get('mission_report_partner_ids')
        for line in self._get_report_data()['missions']:
            if only is not None and line['partner_id'] not in only:
                continue
            if line['partner_id'] not in partner_ids:
                partner_ids.append(line['partner_id'])
        return partner_ids

    @api.model
    def _format_days(self, value):
        """1 -> "1", 0.5 -> "0.5" (in the current language), None -> ""."""
        if value is None:
            return ''
        value = round(float(value), 2)
        if value.is_integer():
            return str(int(value))
        return formatLang(self.env, value, digits=2).rstrip('0')

    def action_open_export(self):
        return {
            'type': 'ir.actions.act_window',
            'name': _("Export to Excel"),
            'res_model': 'mission.activity.report.export',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_report_ids': self.ids},
        }
