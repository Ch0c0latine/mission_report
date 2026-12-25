# Changelog

## 20.0.2.40.4 - 2026-12-23

- "Create the quote" without a service of your own: the days of a daily rate take the new service "Mission days
  (delivered)", invoiced on the validated days (the former one invoiced all the days ordered in advance). A fixed
  price only takes a service invoiced as ordered. Existing products and orders are not changed.
- Travel allowance entered by hand, or an expense moved to an allowance category: no tax (it took the purchase tax
  of the category). Existing expenses are not changed.
- Generated travel allowances carry no tax: they took the purchase tax of their category.
- Activity report at 1440 px: the last days of the month are no longer out of the screen.
- Margin calculations: the headers "Daily rate sold (TJM)" and "Margin over the mission" are whole.
- Odoo 20: the month overview names the mission of an employee who is not a time off officer.
- The title of a new entry of the month overview is in the language of the user.
- Public holidays: the year is written without a thousands separator.
- Margin calculations: only one column is titled "Order".
- Activity report: the scroll bar of the grid stays visible.
- Project: the position of the travel allowances takes the whole width, its last column is no longer cut.
- Current Odoo 20: the icons of the settings are drawn again.
- Uninstalling leaves no menu of the module under Time Off.
- Uninstalling the module gives the Time Off application back its menus and screens. The entries and their
  type stay; the module can be installed again with them.
- The list of sales orders keeps Odoo's delivery date column, hidden, so that the other sales lists open.
- Current Odoo 20: a whole day of a mission counts the working hours of the day again, without the lunch
  break (it could count 0.88 day, or 9 hours).
- Status labels, month and year of a report and the messages of incomplete days are clearer.

## 20.0.2.40.3 - 2026-12-23

- Access rights: a fault is corrected. No migration.
- An order line shared by several missions takes the validated days of all of them (it held those of one
  only). At the next synchronisation the delivered quantity of such a line rises to the total, with a note
  on its order; a quantity corrected by hand is left as it is.
- An employee no longer gives their activity report to another employee; a manager still does.
- Access rights: further faults are corrected. Quota adjustments are read by administrators only.
- Two missions with a line and a service each on one order: each line keeps the days of its mission.
- The menus renamed by the module keep their English name when English is not installed.
- Margin sheets and Excel report templates stay in their companies.

## 20.0.2.40.2 - 2026-12-22

- "New phase" window: the months of the estimate are named in the language of the user (they were always in
  French). Display only: days, amounts and the order created are unchanged; no migration.

## 20.0.2.40.1 - 2026-12-22

Window of an entry, in French:

- No more empty box on a phone for a mission (cell of the hidden time off type).
- "Moment of the day", "day(s)", "Calendar", the supporting document notice and the "See in the overview" link of
  the entry cards are translated.

## 20.0.2.40.0 - 2026-12-22

Ergonomics:

- An approved mission entry can be modified and deleted by its employee while the report of its month is a draft.
  A submitted or validated month is refused by the server too (also when an entry is moved onto it or cancelled);
  the employee can now put their own submitted report back to draft. A validated one stays with the manager.
- The employee can no longer add a mission to a submitted or validated month either (the time off officer can).
- The list of days of a phone also shows the working days without entry.
- The kind of a saved entry (mission or time off) is read-only, and an approved mission cannot become a time off.
- "Approve" and "Refuse" are back on the full page of a time off; they stay in the footer of the calendar windows.
- An entry without mission nor time off type is refused with a message instead of a server error.
- "Validate" and "Back to draft" are shown to those allowed to use them; "Generate the French public holidays"
  to the time off administrators.
- Submitting a report creates one activity for the manager (no e-mail), done when the report is validated or
  sent back.
- Time off: the first type with days left on an allocation is preselected, otherwise none, and the form says why.
  An employee without any mission is told what to do.
- Validating a month with missing days asks for one confirmation naming them and the time off still pending.
- A new report proposes the first month without one. Team reports open on those to validate; lists have cards
  on phones, and the month of the report is a list of days on a narrow screen.
- Calendar boxes show the days and the client; the side panel is folded below 1024 px; the employee field is
  shown to those who enter for others; "1 day" instead of "1 days"; the IGD menu says what IGD are.
- The missing-days warning of a report is translated.

## 20.0.2.39.0 - 2026-12-22

Cases where an invoiced quantity could be wrong, or differ without a word:

- A draft invoice gets a note when the delivered quantity of its lines changes after it was created.
- A new draft invoice holding days of other months than the month it is labelled with says so, month by month.
- Days that are not delivered (unit of the report different from that of the order), counted outside the period of
  the order or of its monthly lines, or a delivered quantity that could not be written are noted on the order.
- Half day product: new field "Replaces the half of", so that the replaced service no longer depends on the order of
  the lines (left empty: the first service, as before).
- Half days are checked on every day of a range, not only the first; unticking "Half days" on an order is refused
  while half-day entries are still to be billed.
- Hours are kept to four decimals per day and rounded once: three days of 7 h 20 make 22 hours, not 21.99.
- Lines sharing days in proportion no longer pile up the rounding on the last one.
- "Days without entry": one mission billed per hour no longer hides the missing days of the whole month.
- An absence in hours over several days is no longer counted in full on each of them.
- A public holiday entered in another time zone stays on its day.
- The month concerned of an invoice no longer changes when it is posted.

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
