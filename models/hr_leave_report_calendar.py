# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class HrLeaveReportCalendar(models.Model):
    _inherit = 'hr.leave.report.calendar'

    # Le calendrier colore chaque saisie selon son type : le champ doit être lisible par tous
    # ceux qui ouvrent la vue d'ensemble (Odoo le réserve aux officiers congés, d'où une erreur
    # d'accès pour un simple responsable). Le nom du type figure déjà dans le titre de la saisie.
    work_entry_type_id = fields.Many2one(groups='base.group_user')

    mission_editable = fields.Boolean(compute='_compute_mission_editable')
    mission_day_start = fields.Float(compute='_compute_mission_day_span')
    mission_day_end = fields.Float(compute='_compute_mission_day_span')

    @api.depends('leave_id')
    @api.depends_context('uid')
    def _compute_mission_editable(self):
        for row in self:
            leave = self.env['hr.leave'].browse(row.sudo().leave_id.id)
            row.mission_editable = bool(leave) and leave.mission_editable

    @api.depends('employee_id', 'request_date_from')
    def _compute_mission_day_span(self):
        """Début et fin de la journée de travail du salarié, ce jour-là (8 h-17 h à défaut) : le
        calendrier y place les barres d'une demi-journée ou d'heures."""
        for row in self:
            start, end = 8.0, 17.0
            employee = row.sudo().employee_id
            calendar = employee.resource_calendar_id
            if calendar and row.request_date_from:
                # Odoo 20 : un calendrier peut compter des durées (hour_from et hour_to à 0), la méthode de
                # l'employé donne les bornes du jour dans les deux cas.
                start, end = employee._get_hours_for_date(row.request_date_from)
            row.mission_day_start, row.mission_day_end = start, end

    @api.depends('employee_id.name', 'leave_id')
    def _compute_name(self):
        """« Camille Exemple · Mission Exemple : 22 jours » pour une mission,
        « Camille Exemple · Congés payés : 2 jours » pour un congé."""
        super()._compute_name()
        for entry in self:
            leave = entry.sudo().leave_id
            if not leave:
                continue
            what = leave.project_id.name if leave.project_id else leave.work_entry_type_id.name
            entry.name = "%s · %s : %s" % (entry.employee_id.name, what or '', leave.duration_display or '')

    def action_mission_edit(self, reopened=False):
        """« Modifier » dans la fenêtre de la saisie : la fiche complète, dans une fenêtre
        (voir leave_edit_action.js), puis le calendrier est relu."""
        self.ensure_one()
        leave = self.env['hr.leave'].browse(self.sudo().leave_id.id)
        leave._mission_check_unlocked()
        return {
            'type': 'ir.actions.client',
            'tag': 'mission_report.edit_leave',
            'params': {'leave_id': leave.id, 'reopened': reopened},
        }

    def action_mission_reopen(self):
        """Modifier une saisie approuvée : elle repasse d'abord en attente d'approbation (le
        process d'hr_holidays n'autorise pas de changer les dates d'une saisie approuvée), puis la
        fiche s'ouvre ; une fois modifiée, elle est approuvée de nouveau."""
        self.ensure_one()
        leave = self.env['hr.leave'].browse(self.sudo().leave_id.id)
        if leave.state in ('validate1', 'validate'):
            if not leave.can_back_to_approve:
                raise UserError(_("Your profile does not allow you to put this entry back to waiting for approval."))
            leave.action_back_to_approval()
        return self.action_mission_edit(reopened=True)

    def action_mission_delete(self):
        """Supprime une saisie refusée ou annulée, avec les droits de l'utilisateur."""
        self.ensure_one()
        leave = self.env['hr.leave'].browse(self.sudo().leave_id.id)
        if leave.state not in ('refuse', 'cancel') and not leave.mission_editable:
            raise UserError(_("Only a refused or cancelled entry can be deleted."))
        leave.unlink()


class HrLeaveDisplayNameMixin(models.AbstractModel):
    _inherit = 'hr.leave.display.name.mixin'

    def _build_leave_display_name(self, tz, leave, employee_name, work_entry_type_display, duration_display):
        # Odoo 20 titre le calendrier et les saisies d'après le type (« Activité ») : une mission porte
        # le nom de sa mission, comme le faisait la vue d'ensemble en 19.
        project = leave.sudo().project_id if 'project_id' in leave._fields else False
        # Odoo passes no type to those who are not time off officers: a mission is named all the same.
        if project:
            work_entry_type_display = project.name
        return super()._build_leave_display_name(
            tz, leave, employee_name, work_entry_type_display, duration_display)
