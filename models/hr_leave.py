# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
import re
from datetime import date, datetime, time, timedelta

import pytz
from markupsafe import Markup

from odoo import models, fields, api, SUPERUSER_ID, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_is_zero, float_round, format_date
from odoo.tools.intervals import Intervals
from odoo.tools.safe_eval import safe_eval
from odoo.tools.translate import code_translations

from .activity_report import INTERNAL, INTERNAL_KEY

#: Names of the leave type that marks a mission entry (the second one is the former, French, name).
ACTIVITY_TYPE_NAMES = ('Activity', 'Activité')
from .work_time import hours_by_day, work_intervals

#: What the employee of a free mission entry changes with elevated rights (Odoo refuses the dates of an
#: approved entry): what the form lets them type, plain values only. Anything else keeps their own rights.
MISSION_SELF_EDIT_FIELDS = frozenset({
    'request_date_from', 'request_date_to', 'request_date_from_period', 'request_date_to_period',
    'request_hour_from', 'request_hour_to', 'request_date_hour_from', 'request_date_hour_to',
    'request_duration', 'mission_duration', 'mission_half', 'project_id', 'work_entry_type_id', 'name'})

#: Computed from the dates and the working schedule: an employee does not set them on a mission entry.
MISSION_COMPUTED_FIELDS = (
    'resource_calendar_id', 'request_unit_half', 'request_unit_hours', 'date_from', 'date_to',
    'number_of_days', 'number_of_hours')
#: Set by Odoo's time rules only, and read by the computation of the durations.
MISSION_ENGINE_FIELDS = ('time_rule_id', 'source_leave_id', 'is_time_rule_trimmed')

#: Context key of a recomputation of the form, set with the token of the module: a client cannot forge it.
FORM_KEY = 'mission_report_form'


class HrLeave(models.Model):
    _inherit = 'hr.leave'

    # "Type of entry" : le type vaut "Activity" pour une mission. Le formulaire,
    # où le champ n'apparaît qu'en mode congé, affiche "Time off".
    work_entry_type_id = fields.Many2one(
        'hr.work.entry.type',
        string='Type of entry',
        required=False,
        default=False,
    )
    project_id = fields.Many2one(
        'project.project',
        string='Mission',
        required=False,
        ondelete='restrict',
        help='Project associated with the mission report entry.'
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Client',
        related='project_id.partner_id',
        store=True,
        readonly=True,
        help='Customer associated with the mission, derived from the project.'
    )
    available_project_ids = fields.Many2many(
        'project.project',
        compute='_compute_available_project_ids',
        # Odoo 20 écarte à la lecture les projets que l'utilisateur ne voit pas ; un projet à l'invitation
        # reste proposé au responsable qui saisit pour un salarié.
        bypass_search_access=True,
        help="Projects with at least one task assigned to the employee of this entry."
    )
    entry_type = fields.Selection(
        [('mission', 'Mission'), ('leave', 'Time off')],
        string='Nature of the entry',
        compute='_compute_entry_type',
        readonly=False,
        help="Switches between a Mission entry (default) and a Time off entry."
    )
    # Own saved mission entry that no submitted or validated report and no posted invoice holds: it can
    # still be modified and deleted, although it is approved.
    mission_editable = fields.Boolean(compute='_compute_mission_editable')
    mission_locked_message = fields.Char(compute='_compute_mission_editable')
    mission_can_choose_employee = fields.Boolean(compute='_compute_mission_can_choose_employee')
    mission_no_leave_right = fields.Boolean(compute='_compute_mission_no_leave_right')
    # Mission facturée à l'heure : la saisie compte des heures. Le type « Activité » est en
    # heures, mais une mission prend par défaut des journées entières ; la durée choisie ici
    # donne la demi-journée ou les heures personnalisées. Odoo 20 n'a plus les cases
    # request_unit_half / request_unit_hours : elles sont reprises ici, calculées, pour que les
    # écrans, les rapports et les appels existants gardent la même lecture.
    mission_hourly = fields.Boolean(
        string="Mission billed per hour", compute='_compute_mission_hourly',
        help="The mission is billed per hour at the date of the entry.")
    mission_duration = fields.Selection(
        [('day', "Whole day"), ('half', "Half day"), ('hours', "Hours")],
        string="Duration", default='day',
        help="Mission billed per hour: a whole day counts the working hours of the day, a "
             "half day half of them, chosen hours exactly their hours.")
    # Mission au jour dont l'affaire accepte les demi-journées : une simple case, sans les heures.
    mission_half_allowed = fields.Boolean(compute='_compute_mission_hourly')
    mission_half = fields.Boolean(
        string="Half day", compute='_compute_mission_half', inverse='_inverse_mission_half',
        help="The entry counts half a day, morning or afternoon.")

    @api.depends('project_id', 'employee_id', 'state', 'request_date_from', 'request_date_to')
    @api.depends_context('uid', 'lang')
    def _compute_mission_editable(self):
        for leave in self:
            # The saved entry, not what is being typed in the form.
            saved = leave._origin
            editable, message = False, False
            if saved.id and saved._mission_is_own_entry():
                reason = saved._mission_lock_reason()
                if reason:
                    message = "%s %s" % (reason, saved._mission_unlock_hint())
                else:
                    editable = True
            leave.mission_editable = editable
            leave.mission_locked_message = message

    def _mission_is_own_entry(self):
        """A mission entry of the user's own employee, neither refused nor cancelled."""
        self.ensure_one()
        entry = self.sudo()
        return bool(entry.project_id) and entry.employee_id.user_id == self.env.user \
            and entry.state not in ('refuse', 'cancel')

    def has_access(self, operation):
        # The form asks for the write access before each recomputation (onchange), which saves nothing: a free
        # mission entry is modified by its employee although approved. write() itself decides what is saved.
        if operation == 'write' and self.env.context.get(FORM_KEY) == INTERNAL and self and all(
                entry._mission_is_own_entry() and not entry._mission_lock_reason() for entry in self):
            return True
        return super().has_access(operation)

    @api.depends('employee_id')
    @api.depends_context('uid')
    def _compute_mission_can_choose_employee(self):
        user = self.env.user
        team = user.has_group('hr_holidays.group_hr_holidays_user') or bool(
            self.env['hr.employee'].sudo().search_count(
                ['|', ('leave_manager_id', '=', user.id), ('parent_id.user_id', '=', user.id)], limit=1))
        for leave in self:
            leave.mission_can_choose_employee = team or leave.employee_id.sudo().user_id != user

    def _mission_default_leave_type(self):
        """The first time off type, in the order of the list, on which the employee has days left.

        A type without allocation (unpaid, sick leave) is never chosen for them: they pick it."""
        self.ensure_one()
        Type = self.env['hr.work.entry.type']
        employee = self.employee_id
        if not employee:
            return Type
        date_from = fields.Date.to_date(self.request_date_from) or fields.Date.context_today(self)
        date_to = fields.Date.to_date(self.request_date_to) or date_from
        Type = Type.with_context(
            employee_id=employee.id, default_employee_id=employee.id, leave_date_from=date_from,
            default_date_from=datetime.combine(date_from, time.min),
            default_date_to=datetime.combine(date_to, time.min))
        # .ids: the origins, the types of a record being typed are not the same records.
        allowed = set(self.allowed_work_entry_type_ids.ids)
        for leave_type in Type.search([('requires_allocation', '=', True)]).filtered(lambda kind: kind.id in allowed):
            if not self._is_activity_leave_type(leave_type) and leave_type.has_valid_allocation \
                    and (leave_type.allows_negative or leave_type.virtual_remaining_leaves > 0):
                return leave_type
        return self.env['hr.work.entry.type']

    @api.depends('entry_type', 'work_entry_type_id', 'employee_id', 'request_date_from', 'request_date_to')
    def _compute_mission_no_leave_right(self):
        for leave in self:
            leave.mission_no_leave_right = leave.entry_type == 'leave' and not leave.work_entry_type_id \
                and not leave._mission_default_leave_type()

    @api.depends('project_id', 'request_date_from')
    def _compute_mission_hourly(self):
        for leave in self:
            project = leave.project_id.sudo()
            leave.mission_hourly = bool(project) and \
                project._mission_billing_unit_on(leave.request_date_from) == 'hour'
            leave.mission_half_allowed = bool(project) and not leave.mission_hourly and \
                project._mission_half_days_on(leave.request_date_from)

    @api.depends('mission_duration')
    def _compute_mission_half(self):
        for leave in self:
            leave.mission_half = leave.mission_duration == 'half'

    def _inverse_mission_half(self):
        for leave in self:
            if leave.mission_half != (leave.mission_duration == 'half'):
                leave.mission_duration = 'half' if leave.mission_half else 'day'

    @api.onchange('mission_half')
    def _onchange_mission_half(self):
        if self.project_id and self.mission_half != (self.mission_duration == 'half'):
            self.mission_duration = 'half' if self.mission_half else 'day'

    request_unit_half = fields.Boolean(
        string="Half day", compute='_compute_request_unit_flags', inverse='_inverse_request_unit_flags',
        help="Half day: a mission entry counts half of the day, morning or afternoon.")
    request_unit_hours = fields.Boolean(
        string="Custom hours", compute='_compute_request_unit_flags', inverse='_inverse_request_unit_flags',
        help="Hours: the entry counts the hours entered.")

    @api.depends('work_entry_type_request_unit', 'project_id', 'mission_duration', 'request_duration')
    def _compute_request_unit_flags(self):
        for leave in self:
            if leave.project_id:
                leave.request_unit_half = leave.mission_duration == 'half'
                leave.request_unit_hours = leave.mission_duration == 'hours'
            else:
                leave.request_unit_half = leave.request_duration in ('am', 'pm')
                leave.request_unit_hours = leave.request_duration == 'specific'

    def _inverse_request_unit_flags(self):
        for leave in self.filtered('project_id'):
            if leave.request_unit_hours:
                leave.mission_duration = 'hours'
            elif leave.request_unit_half:
                leave.mission_duration = 'half'
            else:
                leave.mission_duration = 'day'

    @api.depends('number_of_hours', 'number_of_days', 'work_entry_type_request_unit', 'project_id',
                 'request_date_from')
    def _compute_duration_display(self):
        # Le type « Activité » est en heures : une mission au jour s'affiche tout de même en jours.
        super()._compute_duration_display()
        for leave in self.filtered('project_id'):
            if leave.mission_hourly:
                hours, minutes = divmod(round(abs(leave.number_of_hours) * 60), 60)
                leave.duration_display = "%d:%02d %s" % (hours, minutes, _("hours"))
            else:
                days = float_round(leave.number_of_days, precision_digits=2)
                leave.duration_display = "%s %s" % (
                    self.env['mission.activity.report']._format_days(days), _("day") if abs(days) <= 1 else _("days"))

    @api.depends('project_id', 'partner_id', 'mission_duration')
    @api.depends_context('short_name', 'hide_employee_name', 'groupby', 'lang')
    def _compute_display_name(self):
        super()._compute_display_name()
        # Box of the calendar: the days first (a phone only shows the start), then the client.
        if self.env.context.get('short_name'):
            for leave in self.filtered('project_id'):
                amount = leave.duration_display if leave.mission_hourly \
                    else self.env['mission.activity.report']._format_days(leave.number_of_days)
                who = leave.partner_id or leave.project_id
                leave.display_name = "%s · %s" % (amount, who.sudo().display_name)

    def _get_durations(self, check_work_entry_type=True, resource_calendar=None, additional_domain=None):
        # Une demi-journée de mission compte la moitié des heures du jour, quelle que soit la
        # coupure du calendrier entre le matin et l'après-midi.
        result = super()._get_durations(
            check_work_entry_type=check_work_entry_type, resource_calendar=resource_calendar,
            additional_domain=additional_domain)
        # Des heures saisies, comptées telles quelles quand la société le demande (heures hors horaire).
        for leave in self.filtered(lambda l: l.project_id and l._mission_counts_all_hours() and l.date_from and l.date_to):
            days, _hours = result[leave.id]
            result[leave.id] = (days, sum(leave._mission_hours_by_day().values()))
        for leave in self.filtered(lambda l: l.project_id and l.mission_duration == 'half'
                                   and l.employee_id and l.date_from and l.date_to):
            days, _hours = result[leave.id]
            by_day = leave._mission_hours_by_day()
            if not leave.mission_hourly:
                # Mission au jour : une demie par jour, même quand matin et après-midi sont inégaux.
                days = 0.5 * len(by_day)
            result[leave.id] = (days, sum(by_day.values()))
        return result

    def _get_leaves_on_public_holiday(self):
        # Odoo refuse une saisie sans jour de travail : des heures saisies hors horaire, que la société
        # compte, ne sont pas un jour férié.
        return super()._get_leaves_on_public_holiday().filtered(
            lambda l: not (l.project_id and l._mission_counts_all_hours() and l.number_of_hours))

    def _mission_counts_all_hours(self):
        """Une saisie en heures dont toutes les heures comptent, horaire de travail ou non."""
        self.ensure_one()
        company = (self.employee_id.company_id or self.company_id).sudo()
        return self.mission_duration == 'hours' and company.mission_hours_outside_schedule

    def _plans_hours_on_the_clock(self, worked_hours):
        # Odoo 20 compte à la minute, sur l'horloge, une saisie d'un seul jour. Une mission ne compte
        # que les heures de l'horaire de travail, sauf des heures saisies que la société compte toutes.
        if self.project_id and not self._mission_counts_all_hours():
            return False
        return super()._plans_hours_on_the_clock(worked_hours)

    def _mission_hours_by_day(self):
        """{date: heures} de la saisie, jour par jour, selon le calendrier du salarié.

        Journée entière : les heures de travail du jour ; demi-journée : la moitié
        (le premier jour pris l'après-midi, le dernier le matin, ou le jour seul pris
        le matin ou l'après-midi) ; heures personnalisées : les heures de travail
        comprises entre le début et la fin. Jours fériés exclus.
        """
        self.ensure_one()
        employee = self.employee_id.sudo()
        if not (employee and self.request_date_from and self.request_date_to):
            return {}
        if self._mission_counts_all_hours() and self.date_from and self.date_to:
            # Les heures saisies, découpées par jour (fuseau du salarié), sans regarder l'horaire.
            tz = pytz.timezone(employee.tz or self.tz or 'UTC')
            first = pytz.utc.localize(self.date_from).astimezone(tz)
            last = pytz.utc.localize(self.date_to).astimezone(tz)
            result, day = {}, first.date()
            while day <= last.date():
                start = max(first, tz.localize(datetime.combine(day, time.min)))
                stop = min(last, tz.localize(datetime.combine(day + timedelta(days=1), time.min)))
                hours = (stop - start).total_seconds() / 3600
                if hours > 0:
                    result[day] = round(hours, 4)
                day += timedelta(days=1)
            return result
        if self.mission_duration == 'hours' and self.request_date_from == self.request_date_to:
            # Un seul jour : les heures calculées par Odoo, celles qu'affiche la saisie.
            return {self.request_date_from: round(self.number_of_hours, 4)} if self.number_of_hours else {}
        tz = pytz.timezone(employee.tz or self.tz or 'UTC')
        work, tz = work_intervals(self.env, employee, self.request_date_from, self.request_date_to,
                                  calendar=self.resource_calendar_id, tz=tz)
        if work is None:
            return {}
        if self.mission_duration == 'hours' and self.date_from and self.date_to:
            work = work & Intervals([(pytz.utc.localize(self.date_from).astimezone(tz),
                                      pytz.utc.localize(self.date_to).astimezone(tz),
                                      self.env['resource.calendar.attendance'])])
        result = hours_by_day(work)
        if self.mission_duration == 'half':
            # Une demi-journée de mission vaut pour chaque jour de la plage : trois jours en
            # demi-journée du matin font trois matinées.
            result = {day: hours / 2 for day, hours in result.items()}
        return {day: round(hours, 4) for day, hours in result.items() if hours}

    @api.model
    def _mission_active_company_projects(self, tasks):
        """Les projets de ces tâches, dans les sociétés actives seulement.

        Un projet d'une société non active ferait échouer la lecture du champ dans le client web
        (erreur d'accès multi-société). Recherche en sudo : un projet à l'invitation, que la règle de
        visibilité cacherait à un responsable qui saisit pour un salarié, reste proposé.
        """
        companies = self.env.companies.ids
        found = self.env['project.project'].sudo().search([
            ('id', 'in', tasks.project_id.ids), ('company_id', 'in', companies + [False])])
        # The order of the tasks (the default mission is the first one), not the one of the projects.
        return self.env['project.project'].browse([pid for pid in tasks.project_id.ids if pid in set(found.ids)])

    @api.depends('employee_id')
    def _compute_available_project_ids(self):
        for record in self:
            user = record.employee_id.user_id
            if user:
                # sudo : la règle de visibilité des tâches cacherait celles de l'employé
                # à un responsable qui saisit pour lui ; seuls les projets sont gardés.
                tasks = self.env['project.task'].sudo().search([('user_ids', 'in', user.id)])
                # sudo : Odoo 20 vérifie la lecture des projets à l'écriture du champ, un responsable des
                # congés peut ne pas avoir les droits sur les projets ; seuls leurs identifiants servent.
                record.sudo().available_project_ids = self._mission_active_company_projects(tasks)
            else:
                record.sudo().available_project_ids = self.env['project.project']

    @api.model
    def _mission_projects_for_period(self, employee, date_from, date_to):
        """Missions de l'employé (une tâche lui est assignée) actives sur la période.

        Une mission est écartée quand ses dates, ou celles de toutes ses affaires
        datées, ne touchent pas la période. Dans l'ordre de la liste des missions.
        """
        user = employee.user_id
        if not user:
            return self.env['project.project']
        # sudo : voir _compute_available_project_ids ; seuls les projets sont gardés.
        tasks = self.env['project.task'].sudo().search([('user_ids', 'in', user.id)])
        projects = self._mission_active_company_projects(tasks)
        # Le calendrier (créneau tiré à la souris) peut fournir des datetime ou du texte.
        date_from = fields.Date.to_date(date_from) or fields.Date.context_today(self)
        date_to = fields.Date.to_date(date_to) or date_from

        def active(project):
            project = project.sudo()
            if (project.date_start and project.date_start > date_to) or                     (project.date and project.date < date_from):
                return False
            dated = project.sudo()._mission_all_orders().filtered(
                lambda o: o.mission_date_start and o.mission_date_end)
            return not dated or any(
                o.mission_date_start <= date_to and o.mission_date_end >= date_from for o in dated)

        return projects.filtered(active)

    @api.onchange('employee_id')
    def _onchange_employee_id_mission(self):
        """Une autre personne : sa première mission de la période, si la mission choisie n'est pas la sienne."""
        if self.entry_type == 'leave' or not self.employee_id:
            return
        projects = self._mission_projects_for_period(
            self.employee_id, self.request_date_from, self.request_date_to)
        if self.project_id not in projects:
            self.project_id = projects[:1]

    @api.depends('project_id', 'work_entry_type_id')
    def _compute_entry_type(self):
        for record in self:
            if record.work_entry_type_id and not self._is_activity_leave_type(record.work_entry_type_id):
                record.entry_type = 'leave'
            else:
                record.entry_type = 'mission'

    @api.onchange('entry_type')
    def _onchange_entry_type(self):
        if self.entry_type == 'leave':
            self.project_id = False
            if not self.work_entry_type_id or self._is_activity_leave_type(self.work_entry_type_id):
                self.work_entry_type_id = self._mission_default_leave_type()
            # Without any type yet, the computed nature would fall back to "Mission".
            self.entry_type = 'leave'
        else:
            # Le type « Activité » (en heures) est celui du formulaire dès la saisie : Odoo 20 fonde les
            # heures, les dates et la durée du formulaire sur l'unité du type.
            self.work_entry_type_id = self._get_default_activity_leave_type()
            if not self.project_id:
                self.project_id = self.available_project_ids[:1]

    def onchange(self, values, field_names, fields_spec):
        records = self.with_context(**{FORM_KEY: INTERNAL}) if self else self
        return super(HrLeave, records).onchange(values, field_names, fields_spec)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if 'work_entry_type_id' in res:
            res['work_entry_type_id'] = False
        activity_default = 'work_entry_type_id' in fields_list and not self.env.context.get('default_work_entry_type_id')
        if 'project_id' in fields_list and not res.get('project_id')                 and not self.env.context.get('default_work_entry_type_id'):
            employee = self.env['hr.employee'].browse(res.get('employee_id'))                 or self.env.user.employee_id
            res['project_id'] = self._mission_projects_for_period(
                employee, res.get('request_date_from'), res.get('request_date_to'))[:1].id or False
        if res.get('project_id') and 'mission_duration' in fields_list:
            # Un créneau horaire du calendrier (vue semaine ou jour) : des heures, sur une mission
            # à l'heure seulement.
            hourly = self.env['project.project'].browse(res['project_id']).sudo()._mission_billing_unit_on(
                fields.Date.to_date(res.get('request_date_from'))) == 'hour'
            res['mission_duration'] = 'hours' if hourly and res.get('request_duration') == 'specific' else 'day'
        if activity_default and res.get('project_id'):
            res['work_entry_type_id'] = self._get_default_activity_leave_type().id
        return res

    @api.model
    def _get_default_activity_leave_type(self):
        # requires_allocation is a Boolean (hr_leave_type.py:88), so it must be
        # False - not 'no', which is a truthy string and made every mission
        # entry fail hr_holidays' allocation check.
        # The type normally comes from data/hr_leave_type_data.xml. That record
        # is noupdate, so a pre-existing one created with the wrong value never
        # gets corrected by a module update: check it here and fall back to a
        # correctly configured type instead. Never write to an existing type -
        # Odoo forbids changing a leave type's allocation policy once any leave
        # uses it.
        leave_type = self.env.ref('mission_report.hr_leave_type_activite', raise_if_not_found=False)
        if leave_type and not leave_type.requires_allocation:
            return leave_type
        leave_type = self.env['hr.work.entry.type'].with_context(active_test=False).search(
            [('name', 'in', ACTIVITY_TYPE_NAMES), ('requires_allocation', '=', False)], limit=1)
        if not leave_type:
            leave_type = self.env['hr.work.entry.type'].create({
                'name': 'Activity',
                'code': 'MISSION_ACTIVITY',
                'count_as': 'working_time',
                'time_off_selectable': False,
                'requires_allocation': False,
                'leave_validation_type': 'no_validation',
                'request_unit': 'hour',
                'active': False,
            })
        return leave_type

    def _is_activity_leave_type(self, leave_type):
        """The leave type that marks a mission entry: the record of the module, or one of that name
        (a database from before the module was written in English calls it "Activité")."""
        if not leave_type:
            return False
        marker = self.env.ref('mission_report.hr_leave_type_activite', raise_if_not_found=False)
        return leave_type == marker or leave_type.name in ACTIVITY_TYPE_NAMES

    def _get_mission_only_employees(self):
        """Parmi ces saisies, les employés qui n'ont que des missions.

        Un congé l'emporte sur une mission : il reste le motif d'absence à
        afficher. Le critère mission est project_id : entry_type est calculé
        et non stocké.
        """
        on_mission = self.filtered('project_id').employee_id
        on_leave = self.filtered(lambda leave: not leave.project_id).employee_id
        return on_mission - on_leave

    @api.model
    def _mission_trim_dates(self, vals, employee, start=None, end=None):
        """Une saisie qui commence ou finit sur un jour non travaillé (week-end, jour férié, selon le
        calendrier du salarié) ne l'inclut pas : le début avance au premier jour travaillé, la fin
        recule au dernier. Les jours non travaillés du milieu ne changent pas."""
        if vals.get('request_duration') == 'specific' or vals.get('mission_duration') == 'hours':
            return
        start = fields.Date.to_date(vals.get('request_date_from', start))
        end = fields.Date.to_date(vals.get('request_date_to', end))
        employee = employee.sudo()
        if not (employee and start and end) or end < start:
            return
        work, _tz = work_intervals(self.env, employee, start, end, calendar=employee.resource_calendar_id)
        if work is None:
            return
        days = sorted(hours_by_day(work))
        if not days:
            return
        if start < days[0]:
            vals['request_date_from'] = days[0]
        if end > days[-1]:
            vals['request_date_to'] = days[-1]

    def _mission_is_plain_employee(self):
        return not (self.env.su or self.env.user.has_group('hr_holidays.group_hr_holidays_user'))

    def _mission_recompute_durations(self):
        """Dates and durations of these entries, computed again from what was entered."""
        # Approved at once: computing their dates again is not a change of dates for Odoo to refuse.
        entries = self.filtered(lambda l: l.project_id and l.request_date_from and l.request_date_to).with_context(
            leave_skip_state_check=True)
        if not entries:
            return
        names = [name for name in MISSION_COMPUTED_FIELDS if self._fields[name].store]
        for name in names:
            self.env.add_to_compute(self._fields[name], entries)
        entries._recompute_recordset(names)

    @api.model_create_multi
    def create(self, vals_list):
        activity_type = self._get_default_activity_leave_type()
        Project = self.env['project.project'].sudo()
        plain = self._mission_is_plain_employee()
        if plain and any(vals.get('project_id') for vals in vals_list):
            # Set by a client, it would skip the checks of Odoo.
            self = self.with_context(leave_fast_create=False)
        if plain:
            # Neither by the values nor by the defaults of the context.
            dated = all(vals.get('request_date_from') for vals in vals_list)
            ignored = {'default_%s' % name for name in MISSION_COMPUTED_FIELDS
                       if dated or name not in ('date_from', 'date_to')}
            self = self.with_context({key: value for key, value in self.env.context.items() if key not in ignored})
        for vals in vals_list:
            if vals.get('employee_id') and vals.get('request_date_from') and vals.get('request_date_to'):
                self._mission_trim_dates(vals, self.env['hr.employee'].browse(vals['employee_id']))
            if vals.get('project_id'):
                self._mission_prepare_duration(
                    vals, Project.browse(vals['project_id']), self.env['hr.employee'].browse(vals.get('employee_id')))
                if plain:
                    for name in MISSION_COMPUTED_FIELDS + MISSION_ENGINE_FIELDS:
                        if vals.get('request_date_from') or name not in ('date_from', 'date_to'):
                            vals.pop(name, None)
            if vals.get('project_id') and not vals.get('work_entry_type_id'):
                vals['work_entry_type_id'] = activity_type.id
            elif 'project_id' not in vals and vals.get('work_entry_type_id') and                     not self._is_activity_leave_type(self.env['hr.work.entry.type'].browse(vals['work_entry_type_id'])):
                # Un congé créé par code (congé groupé, import) : pas de mission par défaut.
                vals['project_id'] = False
        self._mission_check_entry_has_type(vals_list)
        leaves = super().create(vals_list)
        if plain:
            leaves._mission_recompute_durations()
        if self.env.context.get(INTERNAL_KEY) != INTERNAL:
            leaves._mission_check_new_entries()
            leaves._mission_flag_drafts({}, leaves._mission_counted())
        return leaves

    def _mission_check_new_entries(self):
        """A mission is not added to a submitted or validated month either, except by the time off officer."""
        if self.env.su or self.env.user.has_group('hr_holidays.group_hr_holidays_user'):
            return
        for leave in self.filtered(lambda leave: leave.project_id and leave.state not in ('refuse', 'cancel')):
            if leave._mission_locking_report():
                leave._mission_check_unlocked()

    def _mission_check_entry_has_type(self, vals_list):
        """Neither a mission nor a time off: hr_holidays would fail on a KeyError instead of saying it."""
        if self.env.context.get('leave_fast_create'):
            return
        if any(not vals.get('work_entry_type_id') for vals in vals_list):
            raise UserError(_("Choose a mission or a time off type before saving the entry."))

    @api.model
    def _mission_prepare_duration(self, vals, project, employee=None):
        """La durée d'une mission : des heures sur une mission à l'heure seulement, une demi-journée
        aussi sur une mission au jour dont l'affaire les accepte.

        La durée d'Odoo 20 (request_duration) et les cases request_unit_half / request_unit_hours se
        déduisent de la durée de la mission : passées par un créneau du calendrier, elles la donnent
        quand la durée n'est pas fournie.
        """
        hours, half = vals.pop('request_unit_hours', False), vals.pop('request_unit_half', False)
        duration = vals.pop('request_duration', None)
        hours, half = hours or duration == 'specific', half or duration in ('am', 'pm')
        if duration in ('am', 'pm') and not vals.get('request_date_from_period'):
            vals['request_date_from_period'] = vals['request_date_to_period'] = duration
        if 'mission_half' in vals:
            ticked = vals.pop('mission_half')
            if ticked:
                vals['mission_duration'] = 'half'
        day = fields.Date.to_date(vals.get('request_date_from'))
        hourly = project._mission_billing_unit_on(day) == 'hour'
        if not hourly:
            if 'mission_duration' not in vals and half and not hours and project._mission_half_days_on(day):
                vals['mission_duration'] = 'half'
            elif vals.get('mission_duration', 'day') == 'day':
                vals['mission_duration'] = 'day'
        elif 'mission_duration' not in vals and (hours or half):
            vals['mission_duration'] = 'hours' if hours else 'half'
        # Odoo 20 tient compte des heures données dès que le type est en heures : seules les heures
        # d'une mission en heures sont gardées ; une demi-journée prend les heures de son moment.
        final = vals.get('mission_duration', 'day')
        if final != 'hours':
            vals.pop('request_hour_from', None)
            vals.pop('request_hour_to', None)
            # Odoo 20 : la plage de dates avec heures du formulaire s'inverse en heures, elle ne vaut que pour
            # des heures saisies.
            vals.pop('request_date_hour_from', None)
            vals.pop('request_date_hour_to', None)
            end = fields.Date.to_date(vals.get('request_date_to')) or day
            if final == 'half' and employee and day:
                period = vals.get('request_date_from_period') or 'am'
                employee = employee.sudo()
                vals['request_hour_from'] = employee._get_hours_for_date(
                    day, 'afternoon' if period == 'pm' else 'morning')[0]
                vals['request_hour_to'] = employee._get_hours_for_date(
                    end, 'afternoon' if period == 'pm' else 'morning')[1]
                # Les dates venues du formulaire sont celles d'une journée entière (le type n'est
                # fixé qu'à la création) : elles se recalculent d'après ces heures.
                vals.pop('date_from', None)
                vals.pop('date_to', None)

    # Champs qui décident des journées d'une saisie : figés une fois la saisie reprise dans un
    # compte rendu soumis ou validé, ou dans une facture comptabilisée.
    MISSION_LOCK_FIELDS = (
        'request_date_from', 'request_date_to', 'date_from', 'date_to', 'request_hour_from',
        'request_hour_to', 'request_duration', 'request_date_from_period', 'request_date_to_period',
        'mission_duration',
        'project_id', 'employee_id')

    def _mission_invoice_label(self, move):
        """L'intitulé d'une facture dans un message : son numéro, ou ce qui dit lequel est le brouillon.

        Un brouillon n'a pas encore de numéro (False ou « / »).
        """
        if move.name and move.name != '/':
            return move.name
        month = format_date(self.env, move.mission_month, date_format='MMMM y')
        if move.ref:
            return _("draft %(ref)s, %(month)s", ref=move.ref, month=month)
        return _("draft of %(month)s", month=month)

    def _mission_unlock_hint(self):
        """What to do to change an entry that a report or an invoice holds."""
        self.ensure_one()
        report = self._mission_locking_report()
        if report.state == 'submitted' and self.employee_id.sudo().user_id == self.env.user:
            return _("Put your report back to draft first (\"Back to draft\" on the report).")
        if not self.env.user.has_group('hr_holidays.group_hr_holidays_user'):
            return _("Ask your manager or the HR officer to reopen the report.")
        return ""

    def _mission_locking_report(self):
        """The submitted or validated report that holds days of the entry."""
        self.ensure_one()
        start = self.request_date_from
        Report = self.env['mission.activity.report'].sudo()
        if not start or not self.employee_id:
            return Report
        return Report.search([
            ('employee_id', '=', self.employee_id.id), ('state', 'in', ('submitted', 'validated')),
            ('date_from', '<=', self.request_date_to or start), ('date_to', '>=', start)], limit=1)

    def _mission_lock_reason(self):
        """Le motif qui interdit de modifier les journées de la saisie, sinon False."""
        self.ensure_one()
        if not self.request_date_from or not self.employee_id:
            return False
        report = self._mission_locking_report()
        if report:
            return _("This entry is part of the report \"%(report)s\" (%(state)s): its days can no "
                     "longer be changed.", report=report.display_name,
                     state=dict(report._fields['state']._description_selection(self.env))[report.state].lower())
        invoices = self._mission_invoices('posted')
        if invoices:
            return _("This entry has been invoiced (%(invoices)s): its days can no longer be changed.",
                     invoices=", ".join(self._mission_invoice_label(move) for move in invoices))
        return False

    def _mission_invoices(self, state):
        """Les factures de la mission de la saisie, pour les mois qu'elle couvre, dans l'état donné."""
        self.ensure_one()
        start = self.request_date_from
        if not start or not self.project_id:
            return self.env['account.move'].sudo()
        first, last = start.replace(day=1), (self.request_date_to or start).replace(day=1)
        return self.project_id.sudo()._mission_all_orders().invoice_ids.filtered(
            lambda m: m.state == state and m.mission_month and first <= m.mission_month <= last)

    def _mission_counted(self):
        """Ce que chaque saisie apporte aux journées d'une mission : rien tant qu'elle n'est pas validée.

        Retourne ``{id: (signature, brouillons concernés)}``.
        """
        result = {}
        for leave in self:
            signature = None
            if leave.state == 'validate' and leave.project_id:
                signature = (leave.employee_id.id, leave.project_id.id, leave.request_date_from, leave.request_date_to,
                             leave.mission_duration, leave.request_duration, leave.request_date_from_period,
                             leave.request_hour_from, leave.request_hour_to)
            drafts = leave._mission_invoices('draft') if signature else self.env['account.move'].sudo()
            result[leave.id] = (signature, drafts, leave.employee_id.name, leave.request_date_from,
                                leave.request_date_to)
        return result

    def _mission_flag_drafts(self, before, after):
        """Une note sur chaque facture brouillon dont les journées viennent de changer.

        Un brouillon ne verrouille pas les saisies, mais ses quantités ne suivent pas d'elles-mêmes.
        """
        changed = {}
        for key in set(before) | set(after):
            old = before.get(key, (None,))
            new = after.get(key, (None,))
            if old[0] == new[0]:
                continue
            for state in (old, new):
                if state[0] is None:
                    continue
                for move in state[1]:
                    changed.setdefault(move, set()).add((state[2], state[3], state[4]))
        for move, entries in changed.items():
            lines = Markup('<br/>').join(
                _("%(employee)s: from %(start)s to %(end)s", employee=name, start=format_date(self.env, start),
                  end=format_date(self.env, end or start))
                for name, start, end in sorted(entries, key=lambda entry: (entry[0] or '', entry[1])))
            move.sudo().message_post(
                body=Markup('%s<br/>%s') % (
                    _("Days of the mission were changed: check the quantities of this draft invoice."), lines),
                message_type='comment', subtype_xmlid='mail.mt_note')

    def _mission_check_unlocked(self):
        for leave in self:
            reason = leave._mission_lock_reason()
            if reason:
                hint = leave._mission_unlock_hint()
                raise UserError("%s %s" % (reason, hint) if hint else reason)

    def _action_user_cancel(self, reason=None):
        # Cancelling takes the days out of a report as deleting does.
        self._mission_check_unlocked()
        return super()._action_user_cancel(reason)

    def _mission_prepare_edit(self, vals=None):
        """Les saisies d'activité se corrigent tant qu'aucun compte rendu soumis ni facture ne les reprend.

        Odoo refuse à un salarié de supprimer une saisie approuvée, et à tous de changer les dates
        d'une saisie approuvée. Ici une saisie d'activité (avec mission) reste modifiable tant qu'elle
        est libre; le salarié corrige ou supprime les siennes, avec les droits d'un responsable.
        Une saisie d'un autre salarié, ou déjà reprise, garde le refus d'Odoo.
        """
        records = self.sudo()
        if not records or not all(leave.project_id for leave in records):
            return self
        # A mission turned into a time off would be a time off nobody approved: no rights of a manager for that.
        changes, vals = vals, vals or {}
        leave_type = vals.get('work_entry_type_id')
        if ('project_id' in vals and not vals['project_id']) or (
                leave_type and not self._is_activity_leave_type(self.env['hr.work.entry.type'].browse(leave_type))):
            if not (self.env.su or self.env.user.has_group('hr_holidays.group_hr_holidays_user')) \
                    and any(leave.state == 'validate' for leave in records):
                raise UserError(_("An approved mission entry cannot become a time off: delete it, then enter "
                                  "the time off."))
        edited = self.with_context(leave_skip_state_check=True)
        if self.env.su or self.env.user.has_group('hr_holidays.group_hr_holidays_user'):
            return edited
        own = all(leave.employee_id.user_id == self.env.user for leave in records)
        if own and self._mission_may_elevate(records, changes) \
                and not any(leave._mission_lock_reason() for leave in records):
            # Nothing of the context of the client goes along (defaults would apply with these rights).
            context = {key: self.env.context[key] for key in ('lang', 'tz', 'igd_watch') if key in self.env.context}
            context.update(allowed_company_ids=self.env.companies.ids, leave_skip_state_check=True)
            return self.with_user(SUPERUSER_ID).with_context(context)
        return edited

    def _mission_may_elevate(self, records, vals):
        """Whether this change (``vals`` None: a deletion) of the employee's own entries is one they are
        given elevated rights for."""
        if vals is None:
            return True
        if not set(vals) <= MISSION_SELF_EDIT_FIELDS \
                or any(leave.state in ('refuse', 'cancel') for leave in records):
            return False
        # Plain values: no relational command, no record to create.
        if any(value is not None and not isinstance(value, (str, int, float, date)) for value in vals.values()):
            return False
        leave_type = vals.get('work_entry_type_id')
        if leave_type and not self._is_activity_leave_type(self.env['hr.work.entry.type'].browse(leave_type)):
            return False
        if 'project_id' in vals and any(leave.project_id.id != vals['project_id'] for leave in records):
            # Another mission: one of theirs, in their companies.
            tasks = self.env['project.task'].sudo().search([('user_ids', 'in', self.env.user.id)])
            if vals['project_id'] not in self._mission_active_company_projects(tasks).ids:
                return False
        return True

    def action_back_to_approval(self):
        self._mission_check_unlocked()
        return super().action_back_to_approval()

    def action_approve(self, check_state=True):
        """Approving a mission entry that is already approved is not an error.

        A reopened entry is approved by the "Approve" button of its window and, as the window
        closes, by action_mission_restore: the two calls can meet, and the second one found the
        entry approved and raised "You cannot approve this leave" in front of the user."""
        done = self.filtered(lambda leave: leave.project_id and leave.state == 'validate')
        return super(HrLeave, self - done).action_approve(check_state=check_state)

    def action_mission_restore(self):
        """Fin d'une réouverture sans ré-approbation : la saisie retrouve son approbation."""
        pending = self.exists().filtered(lambda leave: leave.state == 'confirm')
        if pending:
            pending.action_approve()
        return True

    def unlink(self):
        self._mission_check_unlocked()
        self = self._mission_prepare_edit()
        before = self._mission_counted()
        result = super().unlink()
        self.browse()._mission_flag_drafts(before, {})
        return result

    @api.constrains('date_from', 'date_to', 'employee_id', 'mission_duration')
    def _check_mission_working_day(self):
        """Odoo accepte une demande sans aucun jour travaillé (un dimanche, un jour férié) : une
        durée de 0 jour. Ici elle est refusée."""
        for leave in self:
            if leave.state in ('refuse', 'cancel') or not leave.employee_id:
                continue
            if not (leave.request_date_from and leave.request_date_to):
                continue
            if leave.mission_duration == 'hours':
                continue  # heures saisies : leur durée n'est connue qu'une fois l'enregistrement fait
            # Les heures travaillées selon le calendrier du salarié, jours fériés exclus : la même
            # base que les comptes rendus (Odoo ne calcule pas de durée pour une saisie neuve).
            if float_is_zero(sum(leave._mission_hours_by_day().values()), precision_digits=2):
                raise ValidationError(_(
                    "This period holds no working day (weekend or public holiday): choose other "
                    "dates."))

    def write(self, vals):
        if 'work_entry_type_id' in vals and not vals['work_entry_type_id'] and (
                vals.get('project_id') or ('project_id' not in vals and all(self.sudo().mapped('project_id')))):
            # The form empties the type when the mission changes: the entry keeps its "Activity" type.
            vals = {key: value for key, value in vals.items() if key != 'work_entry_type_id'}
        recompute = False
        if not self.env.context.get(INTERNAL_KEY) == INTERNAL:
            if self._mission_is_plain_employee() and (
                    vals.get('project_id') or ('project_id' not in vals and any(self.sudo().mapped('project_id')))):
                vals = {key: value for key, value in vals.items() if key not in MISSION_COMPUTED_FIELDS + MISSION_ENGINE_FIELDS}
                recompute = 'project_id' in vals
                self = self.with_context(leave_fast_create=False)
            self = self._mission_prepare_edit(vals)
        # Self-heal records still pointing at a stale/misconfigured Activité type
        # (e.g. created before _get_default_activity_leave_type started avoiding
        # writes to existing types) *before* the real write, so Odoo's own
        # validation logic (which runs on every save, not just when
        # work_entry_type_id itself changes) doesn't see the stale value.
        if 'work_entry_type_id' not in vals:
            activity_type = self._get_default_activity_leave_type()
            for record in self:
                project_id = vals.get('project_id', record.project_id.id)
                if project_id and record.work_entry_type_id != activity_type:
                    super(HrLeave, record).write({'work_entry_type_id': activity_type.id})
        internal = self.env.context.get(INTERNAL_KEY) == INTERNAL
        if not internal and any(f in vals for f in self.MISSION_LOCK_FIELDS):
            self.filtered(lambda leave: leave.state not in ('refuse', 'cancel'))._mission_check_unlocked()
        if internal or not any(f in vals for f in self.MISSION_LOCK_FIELDS + ('state',)):
            return self._mission_write(vals)
        before = self._mission_counted()
        result = self._mission_write(vals)
        if recompute:
            self._mission_recompute_durations()
        if any(f in vals for f in self.MISSION_LOCK_FIELDS):
            # Moved onto a month whose report is submitted or validated: refused as well.
            for leave in self.filtered(lambda leave: leave.state not in ('refuse', 'cancel')):
                if leave._mission_locking_report():
                    leave._mission_check_unlocked()
        self._mission_flag_drafts(before, self._mission_counted())
        return result

    def _mission_write(self, vals):
        result = self._mission_write_dates(vals)
        if self.env.context.get('leave_skip_state_check'):
            # Recomputed now, with these rights: the reading that follows the saving of the form would recompute
            # as the employee, and Odoo would refuse the dates of an approved entry.
            self.env.flush_all()
        return result

    def _mission_write_dates(self, vals):
        if 'request_date_from' in vals or 'request_date_to' in vals:
            result = True
            for leave in self:
                leave_vals = dict(vals)
                employee = (self.env['hr.employee'].browse(leave_vals['employee_id'])
                            if leave_vals.get('employee_id') else leave.employee_id)
                leave._mission_trim_dates(leave_vals, employee, leave.request_date_from, leave.request_date_to)
                result = super(HrLeave, leave).write(leave_vals) and result
            return result
        return super().write(vals)

    @api.onchange('project_id')
    def _onchange_project_id(self):
        if self.project_id:
            self.work_entry_type_id = self._get_default_activity_leave_type()

    @api.onchange('mission_duration', 'request_date_from_period')
    def _onchange_mission_half_day_period(self):
        """Mission en demi-journée : un seul moment (matin ou après-midi), le même chaque jour de
        la plage ; la période de la dernière date suit celle de la première."""
        if self.project_id and self.mission_duration == 'half':
            self.request_date_to_period = self.request_date_from_period
            self.request_duration = self.request_date_from_period or 'am'
            self._set_request_hours(day_period='afternoon' if self.request_date_from_period == 'pm' else 'morning')

    def _get_hour_from_to(self, request_date_from, request_date_to, day_period=None, count_non_working_days=False):
        # A day of mission runs from the first to the last working hour of the day. Odoo 20 makes a single
        # day of a working time type last its planned hours from its start, break included: 7 h out of 8.
        if self.project_id and self.mission_duration == 'day' and not day_period:
            employee = self.employee_id.sudo()
            return (employee._get_hours_for_date(request_date_from, None, count_non_working_days)[0],
                    employee._get_hours_for_date(request_date_to, None, count_non_working_days)[1])
        return super()._get_hour_from_to(request_date_from, request_date_to, day_period=day_period,
                                         count_non_working_days=count_non_working_days)

    @api.onchange('project_id', 'request_date_from')
    def _onchange_mission_duration(self):
        # Une mission au jour se saisit en journées entières, ou en demies quand l'affaire les accepte.
        if self.project_id and not self.mission_hourly \
                and not (self.mission_half_allowed and self.mission_duration == 'half'):
            self.mission_duration = 'day'
            # The hours of a half day or of a slot chosen before do not bound the whole day.
            self.request_hour_from = self.request_hour_to = 0.0

    def _mission_days_refusing_duration(self):
        """The days of the entry whose order does not accept its duration (half day or hours): each day of
        the range is read with its own order, not only the first one."""
        self.ensure_one()
        project = self.project_id.sudo()
        start = self.request_date_from
        if not start:
            return [] if self.mission_hourly or (
                self.mission_duration == 'half' and self.mission_half_allowed) else [False]
        end = max(self.request_date_to or start, start)
        refused = []
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            if project._mission_billing_unit_on(day) == 'hour':
                continue
            if self.mission_duration == 'half' and project._mission_half_days_on(day):
                continue
            refused.append(day)
        return refused

    @api.constrains('project_id', 'mission_duration', 'request_date_from', 'request_date_to')
    def _check_mission_duration(self):
        for record in self:
            if not record.project_id or record.mission_duration == 'day' \
                    or not record._mission_days_refusing_duration():
                continue
            raise ValidationError(_(
                "The mission %s is billed per day: an entry counts whole days. Half days need the "
                "\"Half days\" box of the order, hours an order billed per hour (\"Billing\" field).",
                record.project_id.display_name))

    @api.onchange('work_entry_type_id')
    def _onchange_work_entry_type_id(self):
        if self.work_entry_type_id and not self._is_activity_leave_type(self.work_entry_type_id):
            self.project_id = False

    @api.constrains('project_id', 'work_entry_type_id')
    def _check_mission_or_leave_exclusive(self):
        for record in self:
            is_mission = bool(record.project_id)
            is_leave = bool(record.work_entry_type_id) and not self._is_activity_leave_type(record.work_entry_type_id)
            if is_mission == is_leave:
                raise ValidationError(
                    _("An entry must have either a Mission or a Time off, not both nor neither.")
                )

    @api.constrains('project_id', 'employee_id')
    def _check_employee_assigned_to_project(self):
        for record in self:
            if not record.project_id or not record.employee_id:
                continue
            user = record.employee_id.user_id
            has_task = user and self.env['project.task'].sudo().search_count([
                ('project_id', '=', record.project_id.id),
                ('user_ids', 'in', user.id),
            ])
            if not has_task:
                raise ValidationError(
                    _("%(employee)s is not assigned to any task of the project %(project)s.",
                      employee=record.employee_id.name, project=record.project_id.name)
                )

    # --- Vocabulaire : "congé" -> "activité" dans les textes produits par hr_holidays ---
    #
    # Ces chaînes viennent du code Python d'hr_holidays. Un module ne peut pas
    # traduire les chaînes de code d'un autre module (chaque catalogue est chargé
    # depuis le .po du module qui le déclare), et ce ne sont ni des vues ni des
    # libellés de champs : on réécrit donc le texte une fois produit.
    #
    # The substitutions are written for English and French. In another language they find
    # nothing and have no effect: the original text stays, nothing breaks.
    _ACTIVITY_WORDING = {
        # English.
        "The time off has been automatically approved": "The entry has been automatically approved",
        "booked time off which": "entered an activity which",
        # French.
        # Posté par create() quand le type ne demande aucune validation, ce qui
        # est le cas de toutes les missions.
        "Le congé a été automatiquement approuvé":
            "La saisie a été automatiquement approuvée",
        # Bandeau de chevauchement. Fragment commun aux deux variantes du
        # message ("Vous avez déjà..." et "Un employé a déjà...").
        "réservé un congé": "saisi une activité",
    }

    def _apply_activity_wording(self, text):
        for source, replacement in self._ACTIVITY_WORDING.items():
            text = text.replace(source, replacement)
        return text

    def _creation_message(self):
        # Chatter : le message natif est "<nom du modèle> créé", soit
        # "Congés créé" - mauvais vocabulaire et mauvais genre.
        self.ensure_one()
        return _("Activity created")

    # Posté par _validate_leave_request() à la validation, immédiate pour une
    # mission. En français : "Votre Activité planifié le 2026-09-28 08:00:00 a
    # été accepté" - accord masculin écrit pour un nom de congé, date brute.
    _ACCEPTED_MESSAGE = 'Your %(work_entry_type)s planned on %(date)s has been accepted'

    def _is_accepted_message(self, text):
        # Le gabarit est lu dans le catalogue d'hr_holidays, dans la langue du
        # message : la reconnaissance vaut quelle que soit la langue.
        template = code_translations.get_python_translations('hr_holidays', self.env.lang or 'en_US').get(
            self._ACCEPTED_MESSAGE, self._ACCEPTED_MESSAGE)
        pattern = ''
        for index, part in enumerate(re.split(r'%\((work_entry_type|date)\)s', template)):
            if index % 2 == 0:
                pattern += re.escape(part)
            elif part == 'work_entry_type':
                pattern += re.escape(self.work_entry_type_id.display_name or '')
            else:
                pattern += '.+?'
        return bool(re.fullmatch(pattern, text.strip()))

    def _get_accepted_mission_message(self):
        self.ensure_one()
        date_from = format_date(self.env, self.request_date_from)
        if self.request_date_to and self.request_date_to != self.request_date_from:
            return _("Your activity from %(date_from)s to %(date_to)s has been recorded",
                     date_from=date_from, date_to=format_date(self.env, self.request_date_to))
        return _("Your activity of %(date)s has been recorded", date=date_from)

    def message_post(self, **kwargs):
        body = kwargs.get('body')
        if body:
            if len(self) == 1 and self.project_id and self._is_accepted_message(str(body)):
                kwargs['body'] = self._get_accepted_mission_message()
                return super().message_post(**kwargs)
            rewritten = self._apply_activity_wording(str(body))
            if rewritten != str(body):
                kwargs['body'] = Markup(rewritten) if isinstance(body, Markup) else rewritten
        return super().message_post(**kwargs)

    def _compute_dashboard_warning_message(self):
        super()._compute_dashboard_warning_message()
        for record in self:
            if record.dashboard_warning_message:
                record.dashboard_warning_message = self._apply_activity_wording(
                    record.dashboard_warning_message
                )

    # --- Vocabulaire : "congé" -> "activité" dans les autres applications ---
    #
    # À la validation, hr_holidays crée pour chaque saisie un événement dans
    # l'application Calendrier et une absence dans le calendrier de ressources.
    # Leurs noms sont construits en Python par hr_holidays : ils disent "congé"
    # même pour une mission. On les renomme plutôt que de recopier les méthodes
    # d'origine - si leur signature changeait, seul le nom resterait celui
    # d'hr_holidays, sans rien casser.
    #
    # Le critère est project_id : entry_type est calculé et non stocké.

    def _get_activity_meeting_name(self):
        self.ensure_one()
        return _(
            "%(employee)s on assignment: %(duration)s",
            employee=self.employee_id.name,
            duration=self.duration_display,
        )

    def _prepare_holidays_meeting_values(self):
        values_by_user = super()._prepare_holidays_meeting_values()
        missions = {leave.id: leave for leave in self if leave.project_id}
        for meeting_values in values_by_user.values():
            for values in meeting_values:
                # res_id porte l'identifiant de la saisie d'origine.
                leave = missions.get(values.get('res_id'))
                if leave:
                    values['name'] = leave._get_activity_meeting_name()
        return values_by_user

    def _prepare_resource_leave_vals(self):
        values = super()._prepare_resource_leave_vals()
        if self.project_id:
            values['name'] = _("%s: activity", self.employee_id.name)
        return values

    # --- Vocabulaire : menus, actions et champs d'hr_holidays renommés par ce module ---
    #
    # Redéfinir en XML le nom d'un menu ou d'une action d'un autre module n'écrit
    # que la valeur anglaise : la traduction française d'hr_holidays reste en
    # place et l'emporte ("Mes congés", "Tous les congés" dans les menus et le
    # fil d'Ariane). Même chose pour le libellé d'un champ redéfini en Python.
    # On recopie donc, à chaque mise à jour du module, notre valeur vers les
    # autres langues installées.
    #
    # Seuls les champs traduits d'un bloc sont concernés : les vues et les textes
    # d'aide sont traduits par fragments, et nos textes n'y ont pas de traduction.
    _RENAMED_RECORDS = (
        # views/menu_views.xml
        'hr_holidays.menu_hr_holidays_my_leaves',
        'hr_holidays.menu_hr_holidays_dashboard',
        'hr_holidays.menu_hr_holidays_management',
        'hr_holidays.menu_hr_holidays_report',
        'hr_holidays.menu_hr_holidays_configuration',
        'hr_holidays.hr_leave_menu_my',
        'hr_holidays.menu_open_department_leave_approve',
        # views/activity_report_views.xml
        'mission_report.menu_mission_activity_report_all',
        # views/igd_views.xml: renamed, the French of the former name would stay on an update.
        'mission_report.menu_mission_igd',
        'mission_report.action_mission_igd_wizard',
        # views/hr_leave_views.xml
        'hr_holidays.hr_leave_action_my',
        'hr_holidays.hr_leave_action_action_approve_department',
        # views/hr_leave_report_calendar_views.xml
        'hr_holidays.action_hr_holidays_dashboard',
    )
    _RENAMED_FIELDS = (
        # Title of the filter of the entry calendar, which only reads the label of the
        # field: "Time Off Type" of hr_holidays.
        ('hr.leave', 'work_entry_type_id'),
    )
    # The names above, in French (the translation files of the module do not reach the records
    # of another module). The other languages read the English name.
    _RENAMED_FRENCH = {
        'hr_holidays.menu_hr_holidays_my_leaves': "Saisies",
        'hr_holidays.menu_hr_holidays_dashboard': "Vue d'ensemble",
        'hr_holidays.menu_hr_holidays_management': "Management",
        'hr_holidays.menu_hr_holidays_report': "Analyse",
        'hr_holidays.menu_hr_holidays_configuration': "Configuration",
        'hr_holidays.hr_leave_menu_my': "Mes saisies",
        'hr_holidays.menu_open_department_leave_approve': "Saisies de l'équipe",
        'mission_report.menu_mission_activity_report_all': "Comptes rendus de l'équipe",
        'mission_report.menu_mission_igd': "Générer les indemnités de grand déplacement (IGD)",
        'mission_report.action_mission_igd_wizard': "Générer les indemnités de grand déplacement (IGD)",
        'hr_holidays.hr_leave_action_my': "Mes saisies",
        'hr_holidays.hr_leave_action_action_approve_department': "Saisies",
        'hr_holidays.action_hr_holidays_dashboard': "Vue d'ensemble",
        'hr.leave,work_entry_type_id': "Type de saisie",
    }

    @api.model
    def _sync_renamed_records_translations(self):
        langs = [code for code, _name in self.env['res.lang'].get_installed() if code != 'en_US']
        if not langs:
            return
        for xmlid in self._RENAMED_RECORDS:
            record = self.env.ref(xmlid, raise_if_not_found=False)
            if not record:
                continue
            name = record.with_context(lang='en_US').name
            french = self._RENAMED_FRENCH.get(xmlid, name)
            # The English value is said again: without it, Odoo gives it the French one when English is
            # not installed.
            record.update_field_translations(
                'name', dict({lang: french if lang.startswith('fr') else name for lang in langs}, en_US=name))
        for model_name, field_name in self._RENAMED_FIELDS:
            field = self.env['ir.model.fields']._get(model_name, field_name)
            description = field.with_context(lang='en_US').field_description
            french = self._RENAMED_FRENCH.get('%s,%s' % (model_name, field_name), description)
            field.update_field_translations('field_description', dict(
                {lang: french if lang.startswith('fr') else description for lang in langs}, en_US=description))
        # Les libellés de champs sont mis en cache par le registre.
        for cache_name in ('default', 'stable'):
            self.env.transaction.invalidate_ormcache(cache_name)

    def action_mission_show_overview(self):
        """Situe la saisie dans la vue d'ensemble : le mois de son début, tout le monde affiché.

        L'approbateur la voit parmi les autres saisies et la valide, en contexte, avec la
        fenêtre du calendrier.
        """
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('hr_holidays.action_hr_holidays_dashboard')
        context = safe_eval(action.get('context') or '{}', {'uid': self.env.uid})
        context.pop('search_default_my_team', None)
        context.update({
            'initial_date': "%s 00:00:00" % self.request_date_from,
            'mission_scale': 'month',
        })
        action['context'] = context
        return action
