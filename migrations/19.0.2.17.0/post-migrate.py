# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Commission statuses: step kept for the version history, with no effect.

The commission rates belong to each company (Settings): the module no longer carries any rate of its own, so
nothing is written here. Databases already past this version keep the statuses they have.
"""


def migrate(cr, version):
    return
