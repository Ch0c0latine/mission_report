# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import models, fields


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    # Badge de présence (listes et fiches d'employés, carte d'avatar, Discuss) :
    # hr_holidays le passe à "En congé" dès qu'une saisie est en cours, mission
    # comprise. On ajoute une valeur dédiée plutôt que de renommer celle des
    # congés, qui doit rester "En congé".
    #
    # Le préfixe presence_holiday est volontaire : il évite que les composants
    # d'hr_holidays ne retombent sur le cas "présence" par défaut. Le libellé,
    # l'icône et la couleur affichés viennent de static/src/js/presence_status.js.
    hr_icon_display = fields.Selection(selection_add=[
        ('presence_holiday_activity', 'On a mission'),
    ])
    activity_date_to = fields.Date(
        "End of the current mission",
        compute='_compute_activity_date_to',
        help="Last day of the current mission entry. Feeds the presence badge, which "
             "announces the end of a mission and not a return from time off."
    )

    def _get_current_entries(self):
        """Saisies validées couvrant l'instant présent, pour ces employés.

        Mêmes critères que le _compute_leave_status d'hr_holidays, qui décide de
        l'affichage du badge.
        """
        now = fields.Datetime.now()
        return self.env['hr.leave'].sudo().search([
            ('employee_id', 'in', self.ids),
            ('date_from', '<=', now),
            ('date_to', '>=', now),
            ('state', '=', 'validate'),
        ])

    def _compute_activity_date_to(self):
        dates = {}
        # Le critère mission est project_id : entry_type est calculé et non stocké.
        for leave in self._get_current_entries().filtered('project_id'):
            employee_id = leave.employee_id.id
            known = dates.get(employee_id)
            if leave.request_date_to and (known is None or leave.request_date_to > known):
                dates[employee_id] = leave.request_date_to
        for employee in self:
            employee.activity_date_to = dates.get(employee.id, False)

    def _compute_presence_icon(self):
        super()._compute_presence_icon()
        # Odoo 20 ne compte comme absence que les types d'absence : une mission, temps de travail, ne passe
        # plus l'employé « En congé ». Le badge dédié est posé pour toute mission en cours qui n'est pas
        # doublée d'un congé (un congé l'emporte, voir _get_mission_only_employees).
        on_mission = self._get_current_entries()._get_mission_only_employees()
        (self & on_mission).update({
            'hr_icon_display': 'presence_holiday_activity',
        })

    def _compute_leave_status(self):
        # leave_date_to est le jour de retour d'un congé. Discuss l'affiche en
        # « Utilisateur en congé » (carte d'avatar, bandeau de conversation, mentions) :
        # sans objet pour un salarié en mission, qui travaille.
        super()._compute_leave_status()
        on_mission = self._get_current_entries()._get_mission_only_employees()
        (self & on_mission).update({
            'leave_date_from': False,
            'leave_date_to': False,
        })


class HrEmployeePublic(models.Model):
    _inherit = 'hr.employee.public'

    # Le badge s'affiche aussi sur les fiches publiques, qui lisent les valeurs
    # de hr.employee.
    activity_date_to = fields.Date(
        "End of the current mission", compute='_compute_activity_date_to')

    def _compute_activity_date_to(self):
        self._compute_from_employee('activity_date_to')
