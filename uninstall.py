# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
"""Hook of uninstallation.

The module moves the menus of Time Off under its own application and renames some of its
screens. Odoo does not undo this on its own: the menus would end up as applications at the
root and the Time Off application would disappear. They are read again from the files of
Time Off, as Odoo wrote them.
"""
from copy import deepcopy

from lxml import etree

from odoo.modules.module import get_manifest
from odoo.tools import file_open
from odoo.tools.convert import xml_import

NATIVE_MODULE = 'hr_holidays'

#: Records of Time Off that the module writes over.
NATIVE_RECORDS = frozenset({
    'hr_leave_action_my',
    'hr_leave_action_action_approve_department',
    'action_hr_holidays_dashboard',
    'hr_leave_report_calendar_view',
    'hr_leave_report_calendar_year_view',
    'menu_hr_holidays_my_leaves',
    'menu_hr_holidays_dashboard',
    'menu_hr_holidays_management',
    'menu_hr_holidays_report',
    'menu_hr_holidays_configuration',
    'hr_leave_menu_my',
    'menu_open_department_leave_approve',
})

#: Their priority, which the files of Time Off do not state.
NATIVE_VIEWS = ('hr_leave_report_calendar_view', 'hr_leave_report_calendar_year_view')
DEFAULT_PRIORITY = 16

PROJECT_TABS = ('embedded_action_project_entries_tasks', 'embedded_action_project_entries_dashboard')

#: The type of the mission entries, which stay in the database.
ENTRY_TYPE = 'hr_leave_type_activite'


def uninstall_hook(env):
    restore_time_off(env)
    remove_project_tabs(env)
    keep_entry_type(env)


def remove_project_tabs(env):
    """The tabs of the projects call a method that leaves with the module.

    Odoo refuses to delete a tab written by a module: the tab loses that name first."""
    for name in PROJECT_TABS:
        tab = env.ref('mission_report.' + name, raise_if_not_found=False)
        if not tab:
            continue
        env['ir.model.data'].search([('module', '=', 'mission_report'), ('name', '=', name)]).unlink()
        tab.invalidate_recordset()
        tab.unlink()


def restore_time_off(env):
    """Write the records of Time Off again, from its own data files, with their translations."""
    root = etree.Element('odoo')
    found = set()
    for path in get_manifest(NATIVE_MODULE).get('data', []):
        if not path.endswith('.xml'):
            continue
        with file_open('%s/%s' % (NATIVE_MODULE, path), 'rb') as stream:
            document = etree.parse(stream)
        for element in document.iter('record', 'menuitem'):
            if element.get('id', '').removeprefix(NATIVE_MODULE + '.') not in NATIVE_RECORDS:
                continue
            found.add(element.get('id').removeprefix(NATIVE_MODULE + '.'))
            element = deepcopy(element)
            # A menu written under another one in the file keeps that parent.
            if element.tag == 'menuitem':
                for child in element.findall('menuitem'):
                    element.remove(child)
            root.append(element)
    xml_import(env, NATIVE_MODULE, {}, 'init').parse(root)
    remove_added_menus(env, NATIVE_RECORDS - found)
    for name in NATIVE_VIEWS:
        env.ref('%s.%s' % (NATIVE_MODULE, name)).priority = DEFAULT_PRIORITY
    env.flush_all()
    env['ir.module.module'].search([('name', '=', NATIVE_MODULE)])._update_translations(overwrite=True)


def remove_added_menus(env, names):
    """A menu that this version of Time Off no longer writes was created by the module."""
    for name in names:
        record = env.ref('%s.%s' % (NATIVE_MODULE, name), raise_if_not_found=False)
        if record and record._name == 'ir.ui.menu':
            record.unlink()


def keep_entry_type(env):
    """The entries stay after the uninstallation: their type stays with them."""
    env['ir.model.data'].search([('module', '=', 'mission_report'), ('name', '=', ENTRY_TYPE)]).unlink()
