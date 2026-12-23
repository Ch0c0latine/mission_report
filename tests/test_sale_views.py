# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""The lists of the sales application, built on the one the module adds its columns to."""
from odoo.tests.common import TransactionCase


class TestSaleViews(TransactionCase):

    def test_sales_lists_open(self):
        for xmlid in ('sale.sale_order_tree', 'sale.view_order_tree', 'sale.view_quotation_tree',
                      'sale.view_quotation_tree_with_onboarding'):
            view = self.env.ref(xmlid)
            arch = self.env['sale.order'].get_view(view.id, 'list')['arch']
            self.assertIn('mission_delivery_date', arch, xmlid)
