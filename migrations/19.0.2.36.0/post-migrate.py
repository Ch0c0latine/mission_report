# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Coût de structure par jour travaillé, pour la seule société principale (GreenEngine).

Réel 2025-2026 : 83 EUR par jour travaillé. La société principale passe à 83 EUR par jour et ses frais fixes en
pourcentage de la paie chargée tombent à 0, pour ne pas compter deux fois les mêmes frais. Les autres sociétés
(Trop Tard Conseil) gardent 0 par jour et leur taux. Rien n'est écrit si un coût par jour est déjà réglé.
Les fiches de marge déjà faites gardent leurs chiffres : elles ont copié leurs taux à leur création.
"""


def migrate(cr, version):
    cr.execute("""UPDATE res_company SET mission_overhead_daily = 83.0, mission_overhead_rate = 0.0
                  WHERE id = (SELECT res_id FROM ir_model_data WHERE module = 'base' AND name = 'main_company'
                              AND model = 'res.company')
                    AND COALESCE(mission_overhead_daily, 0.0) = 0.0""")
