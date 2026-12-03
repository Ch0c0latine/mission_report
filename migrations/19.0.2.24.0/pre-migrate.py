# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Calcul de marge : une fiche par commande.

Les commandes qui avaient plusieurs fiches ne gardent que la plus récente : les autres fiches restent, sans
commande, pour que la contrainte « une fiche par commande » puisse être posée.
"""


def migrate(cr, version):
    # Une base plus ancienne que le calcul de marge (ou que son lien à la commande) n'a rien à dédoublonner.
    cr.execute("""SELECT 1 FROM information_schema.columns
                  WHERE table_name = 'mission_margin' AND column_name = 'order_id'""")
    if not cr.fetchone():
        return
    cr.execute("""
        UPDATE mission_margin m SET order_id = NULL
        WHERE m.order_id IS NOT NULL
          AND m.id <> (SELECT MAX(o.id) FROM mission_margin o WHERE o.order_id = m.order_id)""")
