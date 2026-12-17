# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Hook of installation.

On a database where the sales application is installed before this module, rows of
res.company and sale.order already exist and other modules may read them as soon as the
fields are declared, before the update has created the columns. The columns of the
billing unit are therefore created here, filled with the default value, before anything
else is loaded. The update then finds them and keeps them: nothing changes for a database
where the module is already installed (the hook only runs at the first installation).
"""

COLUMNS = (
    ('res_company', 'mission_billing_unit_default'),
    ('sale_order', 'mission_billing_unit'),
)


def pre_init_hook(env):
    cr = env.cr
    for table, column in COLUMNS:
        cr.execute("SELECT to_regclass(%s)", (table,))
        if not cr.fetchone()[0]:
            continue
        cr.execute('ALTER TABLE "%s" ADD COLUMN IF NOT EXISTS "%s" varchar' % (table, column))
        cr.execute('UPDATE "%s" SET "%s" = %%s WHERE "%s" IS NULL' % (table, column, column), ('day',))
