# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Odoo 20 draws its own icon names only: the former "fa-" and "oi-" names show as a dash."""
import re

from lxml import etree

from odoo.modules.module import get_manifest
from odoo.tests.common import TransactionCase
from odoo.tools import file_open

MODULE = __name__.split('.')[2]


class TestIcons(TransactionCase):

    def test_no_former_icon_name_in_the_views(self):
        for path in get_manifest(MODULE)['data']:
            if path.endswith('.xml'):
                with file_open('%s/%s' % (MODULE, path)) as stream:
                    self.assertFalse(re.findall(r'icon="(?:fa|oi)-[\w-]*"', stream.read()), path)
