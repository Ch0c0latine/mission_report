# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""What differs between Odoo 19 and Odoo 20 for this module."""


def binary_bytes(value):
    """The bytes held by a Binary field or by the raw field of an attachment (a BinaryValue since Odoo 20)."""
    if not value:
        return b""
    return value.content if hasattr(value, "content") else bytes(value)
