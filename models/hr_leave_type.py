# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from odoo import models


class HrLeaveType(models.Model):
    _inherit = 'hr.leave.type'

    def _load_records_write(self, values):
        # A reinstallation reads the type of the module again, over the one the entries kept.
        # Writing a value it already has would make Odoo compute the dates of those entries
        # again, which it refuses once they are approved.
        if self == self.env.ref('mission_report.hr_leave_type_activite', raise_if_not_found=False):
            values = {name: value for name, value in values.items()
                      if self._fields[name].convert_to_write(self[name], self) != value}
            if not values:
                return True
        return super()._load_records_write(values)
