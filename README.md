# Mission Activity Reports (mission_report)

Odoo 19 module for consulting and service companies: monthly activity report (CRA) by mission, a timesheet
alternative. People log the days (or hours) worked on each mission in the Time Off calendar, a monthly report
gathers them, and once validated the days become the delivered quantity of the sales order lines, so that the
invoices follow the days delivered. Also PDF and Excel reports, phases of a mission, long-distance allowances
(IGD) and a mission margin calculation.

Technical name: `mission_report`. License: LGPL-3. Publisher: T.T.C. SAS. Support: ttc@green-engine.eu.
The page of the Odoo Apps store is `static/description/index.html`.

## Requirements and limits

- Odoo 19; the Odoo apps Time Off, Project, Sales (`sale_project`) and Expenses (installed with the module).
- Python package `openpyxl` (declared in the manifest): `pip install openpyxl`.
- Built in France (public holidays, URSSAF allowance scale, French month tokens in invoice labels).
- Known limit: the module assumes a product invoiced on delivered quantities.
- Optional sibling module `expense_scan` (same publisher): see Installation below.

## Installation

Self-sufficient: it needs the Odoo apps Time Off, Project, Sales (`sale_project`) and
Expenses, and no other module. If the receipt scanner `expense_scan` is installed too, the
re-invoiced expenses follow the period of each order and the e-mail of an invoice carries
their Excel table (model chosen on the project) and receipts; without it nothing changes.

## Margin calculation settings

The module carries no rate of any company: the employer and employee charges, the fixed costs (a percentage
and an amount per day worked), the commission thresholds and cap and the commission statuses are all set
per company in the Settings, and start at zero. A company without any commission status gets one neutral
status with every rate at zero. A module that adds fields to the order can complete the quote made from a
calculation by overriding `mission.margin._prepare_order_values`.

## Invoicing the days

When a monthly activity report is validated, its days per mission are added to
the **delivered quantity** of the order line the mission's project belongs to
(the project's sales order item, and the other service lines of the order that
carry the project). Nothing is typed by hand: the next invoice takes the days
delivered since the last one. A report sent back to draft takes its days back.
A daily task does the same for every validated report, as a safety net.
An order can instead be billed by the hour (Billing, under the project; default in the Sales
settings): its entries are then full days, half days or custom hours counted in hours, and the
validated hours, never added to days, become the delivered quantity of its lines in hours.
An order billed per day can accept half days ("Half days" box): the entry takes a "Half day"
switch, and a half day delivers half a unit of its service lines. When half a day has a price of
its own, add to the order a service marked "Half day of a mission" on the product: each half day
then delivers one unit of it, in place of half a unit of the first service of the order.

Needs `sale_project`. Lines whose quantity is not delivered by hand (for
example from timesheets) are left alone.

## Several orders for one mission (volets)

A mission has one project per order, but orders follow one another on the same
project. Each order carries a start and an end date (under the project, in the
invoicing group). As soon as a project has several orders, the dates are
required and must not overlap; when they are empty they are read from the title
of the order's note ("Volet 2 : période du 01/10/2026 au 31/03/2027"). Validated
days and re-invoiced expenses go to the order whose period holds their date.

**New volet** (button on the order) copies the order, with the same customer,
project and conditions, on new dates. The working days of the people on the
mission (their work schedule, public holidays and the time off already booked
deducted) give one day line per month of the volet, at the price of the
original order, each with its period: validated days go to the line of their
month. The description of the service and the sentence on expenses are fields
of the order (Prestation tab), copied to the new volet, the note keeps only the
terms; the quote prints the volet title and the monthly detail from them. The
public holidays of the years concerned must be entered first (Activité >
Configuration > Generate French public holidays).

## IGD

The monthly average of IGD agreed on a mission (administrators only) drives
"Generate IGD" in Expenses: lodging first, then meals, up to the amount, with
catch-up of the earlier months. The result window says what was created (the
detail by month is shown to administrators only) or why nothing was, with a link
to the person's entries of that month.

Mission days removed afterwards (entry deleted or refused) take away the IGD of
that month still in draft: generating again follows the days left. On the
mission, the quota table shows apart the IGD of months with no day entered and
no adjustment, which count for no quota.

IGD expenses (lodging, meals) are never re-invoiced: with the receipt scanner installed, they
are created, or switched to an IGD product, as "No" rather than "To decide", which would hold their
approval for a choice nobody has to make.

## Reports and quotes

A monthly activity report not yet validated shows how many working days have neither a mission nor
a time off entered: a month validated incomplete is invoiced incomplete.

On a quote, the label of a day line ("04/01/2027 – 31/01/2027") and its period dates follow each
other: the PDF prints the period. On the invoice, an expense line created with an estimate of the
previous phases reads "Actual expenses of <month>" instead of the estimate.

## Overview

The overview opens on the year. A click on an entry opens it; a click on a day
or a drag over several days creates one; in the yearly view the entries of a day
show on hover and a month title leads to that month. The "Year" button of the
monthly view goes back.
