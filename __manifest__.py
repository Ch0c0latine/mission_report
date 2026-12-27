# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
{
    'name': 'Mission Activity Reports',
    'version': '19.0.2.40.3',
    'summary': "Monthly activity report (CRA, compte rendu d'activité): a mission report and consultant timesheet alternative, by day or hour. Daily rate, days delivered on sales orders.",
    'description': """
Mission Activity Reports
========================
Employees log the days (or hours) worked on each mission in the Time Off calendar.
A monthly activity report gathers them; once validated, the days become the delivered
quantity of the sales order lines of the mission, so that invoices follow the days delivered.
Also: PDF and Excel reports, phases of a mission, long-distance allowances, mission margin.
Requires the Python package openpyxl. Works with the sibling module expense_scan (optional).
    """,
    'category': 'Human Resources',
    'images': [
        'static/description/steps_screenshot.png',
        'static/description/main_screenshot.png',
    ],
    'author': 'T.T.C. SAS',
    'support': 'ttc@green-engine.eu',
    'website': 'https://github.com/Ch0c0latine/mission_report',
    'license': 'LGPL-3',
    'external_dependencies': {'python': ['openpyxl']},
    'depends': [
        'base',
        'mail',
        'hr',
        'hr_holidays',
        # Pont auto-installé avec hr_holidays. Il patche lui aussi le badge de
        # présence : en dépendre charge notre patch après le sien, sans quoi il
        # affiche l'avion pour toute valeur contenant "holiday".
        'hr_holidays_homeworking',
        'project',
        # Les journées validées alimentent les lignes de commande des missions.
        'sale_project',
        # Les IGD sont des dépenses. Le module expense_scan, s'il est installé, complète le
        # courriel de facture (tableau des frais, justificatifs) : il n'est pas requis.
        'hr_expense',
    ],
    'data': [
        'security/ir.model.access.csv',
        'security/margin_security.xml',
        'data/igd_rates.xml',
        'data/margin_product.xml',
        'data/candidate_tag.xml',
        'data/hr_leave_type_data.xml',
        'views/hr_leave_views.xml',
        'views/menu_views.xml',
        'views/hr_leave_report_calendar_views.xml',
        'views/hr_leave_reporting.xml',
        'views/hr_employee_views.xml',
        'security/activity_report_security.xml',
        'report/activity_report.xml',
        'views/activity_report_views.xml',
        'data/activity_report_template_data.xml',
        'data/wording_data.xml',
        'data/cron_sale_delivered.xml',
        'data/cron_reminders.xml',
        'views/sale_order_views.xml',
        'views/project_entries.xml',
        'views/invoice_mission_views.xml',
        'data/mail_template_invoice.xml',
        'views/igd_views.xml',
        'views/volet_views.xml',
        'views/res_config_settings_views.xml',
        'views/margin_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'mission_report/static/src/scss/mission_report.scss',
            'mission_report/static/src/js/translation_overrides.js',
            'mission_report/static/src/js/presence_status.js',
            'mission_report/static/src/js/leave_edit_action.js',
            'mission_report/static/src/js/overview_calendar.js',
            'mission_report/static/src/js/margin_slider.js',
            'mission_report/static/src/js/margin_donut.js',
            'mission_report/static/src/js/margin_form.js',
            'mission_report/static/src/xml/margin_slider.xml',
            'mission_report/static/src/xml/margin_donut.xml',
            'mission_report/static/src/xml/margin_form.xml',
            'mission_report/static/src/xml/calendar_year_button.xml',
            'mission_report/static/src/xml/avatar_card_resource_popover.xml',
        ],
    },
    'pre_init_hook': 'pre_init_hook',
    'uninstall_hook': 'uninstall_hook',
    'installable': True,
    'application': True,
}
