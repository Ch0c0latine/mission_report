# Changelog

## 20.0.2.38.3 - 2026-12-18

- Margin sheet: "Save in the order" no longer fails with a JavaScript error (the action of the conditions wizard lacked its views).
- Time off entry: "Approve" on an entry already approved is no longer an error.
- Edit window of an entry: the title and the deletion confirmation are translated.
- The buttons of the entry popup (Edit, Reopen to edit, Delete) are translated again (the French catalogue named the old view).

## 19.0.2.38.2 - 2026-12-18

- Odoo Apps Store page: manifest summary and description, `static/description/index.html` with screenshots,
  banner, README.
- The title of the Overview action (shown in the breadcrumb) has an English source text too, with its French
  translation; before, it showed "Vue d'ensemble" in every language on a new database.

## 19.0.2.38.1 - 2026-12-18

- Preventive measure: a pre-init hook creates the columns `res_company.mission_billing_unit_default` and
  `sale_order.mission_billing_unit` (filled with `day`) on the first installation. An installation on a new database
  with Sales already installed once failed with "column res_company.mission_billing_unit_default does not exist"
  (seen on 2.37.0); the cause could not be reproduced on 2.38.0 (five installation scenarios pass), so this hook is
  defensive. If the error comes back, please report the full traceback.
- The menus "Overview" and "Analysis" have an English source text (French translation kept).
  The Time Off dashboard menu is renamed: the next module update applies it to an existing database.

## 19.0.2.38.0 - 2026-12-17

- First public release of the module under the name "Mission Activity Reports".
