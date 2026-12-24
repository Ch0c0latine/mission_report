# -*- coding: utf-8 -*-
# Copyright 2026 T.T.C. SAS
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl-3.0).
from datetime import date

from odoo.exceptions import UserError

from .test_sale_delivery import TestSaleDelivery


class TestIgd(TestSaleDelivery):
    """IGD du mois d'après le montant moyen prévu sur la mission."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # These tests read the French texts of the module.
        cls.env['res.lang']._activate_lang('fr_FR')
        cls.env = cls.env(context=dict(cls.env.context, lang='fr_FR'))
        Product = cls.env['product.product']
        cls.lodging = Product.create({'name': 'IGD logement test', 'can_be_expensed': True,
                                      'standard_price': 48.30})
        cls.meal = Product.create({'name': 'IGD repas test', 'can_be_expensed': True,
                                   'standard_price': 36.40})
        cls.real_meal = Product.create({'name': 'Repas réel test', 'can_be_expensed': True})
        cls.company.write({
            'igd_lodging_product_id': cls.lodging.id, 'igd_meal_product_id': cls.meal.id,
            'igd_real_meal_product_ids': [(6, 0, cls.real_meal.ids)]})
        cls.project_a.igd_monthly_budget = 500.0

    def _generated(self):
        self.env['mission.igd.wizard'].create({
            'employee_ids': [(6, 0, self.employee.ids)],
            'report_month': '5', 'report_year': '2031'}).action_generate()
        return self.env['hr.expense'].search([
            ('employee_id', '=', self.employee.id), ('igd_generated', '=', True)], order='date, id')

    def test_the_position_tells_what_is_left_to_catch_up(self):
        """After a month is generated, the position gives the quota, the adjustments, what was created and the balance."""
        self._generated()
        position = self.env['mission.igd.position'].search([
            ('project_id', '=', self.project_a.id), ('employee_id', '=', self.employee.id)])
        self.assertEqual(len(position), 1)
        created = 9 * 48.30 + 2 * 36.40
        self.assertEqual(position.months, 1)
        self.assertAlmostEqual(position.quota, 500.0)
        self.assertAlmostEqual(position.paid, created)
        self.assertAlmostEqual(position.balance, 500.0 - created)
        # An adjustment is read at once, without generating again: the balance follows it.
        self.env['mission.igd.adjustment'].create({
            'project_id': self.project_a.id, 'employee_id': self.employee.id,
            'month': date(2031, 5, 1), 'amount': 100.0})
        position.invalidate_recordset()
        self.assertAlmostEqual(position.adjustment, 100.0)
        self.assertAlmostEqual(position.balance, 600.0 - created)
        # Generating again keeps one line, and the button recomputes it from the IGD created.
        self._generated()
        self.assertEqual(self.env['mission.igd.position'].search_count([('project_id', '=', self.project_a.id)]), 1)
        position.write({'months': 0, 'last_month': False})
        self.project_a.action_igd_refresh_position()
        position.invalidate_recordset()
        self.assertEqual(position.months, 1)
        self.assertEqual(position.last_month, date(2031, 5, 1))

    def test_days_removed_after_generating_take_the_drafts_away(self):
        """Mission days removed once the IGD are generated: the month's drafts go, the others stay."""
        entry = self.env['hr.leave'].search([
            ('employee_id', '=', self.employee.id), ('project_id', '=', self.project_a.id),
            ('request_date_from', '=', date(2031, 5, 5))])
        expenses = self._generated()
        self.assertTrue(expenses)
        # Days added to another mission of the month: the IGD of mission A stay.
        self._entry(self.project_b, '2031-05-19', '2031-05-20')
        self.assertTrue(expenses.exists())
        # The entry refused: its days are gone, so are the drafts of the month.
        entry.action_refuse()
        self.assertFalse(expenses.exists())
        self.assertFalse(self._generated(), "no day left, nothing generated")

    def test_an_entry_deleted_after_generating_takes_the_drafts_away(self):
        entry = self._entry(self.project_a, '2031-06-02', '2031-06-06')
        wizard = self.env['mission.igd.wizard'].create({
            'employee_ids': [(6, 0, self.employee.ids)], 'report_month': '6', 'report_year': '2031'})
        wizard.action_generate()
        june = wizard.created_expense_ids
        self.assertTrue(june)
        may = self._generated() - june
        self.assertTrue(may)
        entry.unlink()
        self.assertFalse(june.exists())
        self.assertEqual(may.exists(), may, "the other months keep their IGD")

    def test_the_position_shows_igd_without_days(self):
        """IGD of a month without any day and without adjustment are shown apart."""
        self._generated()
        position = self.env['mission.igd.position'].search([
            ('project_id', '=', self.project_a.id), ('employee_id', '=', self.employee.id)])
        self.assertAlmostEqual(position.unbacked, 0.0)
        # An IGD entered by hand in June, a month without any day on the mission.
        june = self.env['hr.expense'].create({
            'name': 'IGD juin', 'employee_id': self.employee.id, 'product_id': self.lodging.id,
            'date': date(2031, 6, 10), 'quantity': 1, 'project_id': self.project_a.id})
        position.write({'last_month': date(2031, 6, 1)})
        position.invalidate_recordset()
        self.assertAlmostEqual(position.unbacked, june.total_amount)
        # An adjustment on June gives the month a reason: nothing left apart.
        self.env['mission.igd.adjustment'].create({
            'project_id': self.project_a.id, 'employee_id': self.employee.id,
            'month': date(2031, 6, 1), 'amount': 48.30})
        position.invalidate_recordset()
        self.assertAlmostEqual(position.unbacked, 0.0)

    def test_lodging_first_then_meals_up_to_the_budget(self):
        expenses = self._generated()
        lodging = expenses.filtered(lambda e: e.product_id == self.lodging)
        meals = expenses.filtered(lambda e: e.product_id == self.meal)
        self.assertEqual(len(lodging), 9, "one lodging per day of presence")
        self.assertEqual(len(meals), 2, "meals top up to approach 500")
        self.assertAlmostEqual(sum(expenses.mapped('total_amount')), 9 * 48.30 + 2 * 36.40)
        self.assertEqual(set(expenses.project_id.ids), {self.project_a.id})

    def test_a_generated_allowance_carries_no_tax(self):
        """Flat allowances: the purchase tax of the category is not taken over."""
        tax = self.env['account.tax'].create({
            'name': "IGD taxe", 'amount': 10.0, 'type_tax_use': 'purchase', 'company_id': self.company.id})
        (self.meal | self.lodging).write({'supplier_taxes_id': [(6, 0, tax.ids)]})
        expenses = self._generated()
        self.assertFalse(expenses.tax_ids)
        self.assertEqual(set(expenses.mapped('tax_amount')), {0.0})

    def test_no_meal_on_a_day_with_a_real_meal(self):
        self.env['hr.expense'].create({
            'name': 'Déjeuner', 'employee_id': self.employee.id, 'product_id': self.real_meal.id,
            'date': date(2031, 5, 5), 'total_amount_currency': 20.0})
        meals = self._generated().filtered(lambda e: e.product_id == self.meal)
        self.assertNotIn(date(2031, 5, 5), meals.mapped('date'))
        self.assertEqual(len(meals), 2)

    def _real_meal(self, day, **values):
        return self.env['hr.expense'].create(dict({
            'name': 'Déjeuner', 'employee_id': self.employee.id, 'product_id': self.real_meal.id,
            'date': day, 'total_amount_currency': 20.0}, **values))

    def test_a_real_meal_entered_later_takes_the_draft_meal_allowance_away(self):
        meals = self._generated().filtered(lambda e: e.product_id == self.meal)
        day = meals[0].date
        others = self._generated().filtered(lambda e: e.product_id != self.meal)
        meal = self._real_meal(day)
        left = self.env['hr.expense'].search([('employee_id', '=', self.employee.id), ('product_id', '=', self.meal.id),
                                              ('date', '=', day)])
        self.assertFalse(left, "the meal allowance of that day is gone")
        self.assertEqual(others.exists(), others, "the lodging allowances stay")
        self.assertIn("a été retirée", " ".join(meal.message_ids.mapped('body')))

    def test_a_meal_allowance_is_not_approved_on_a_day_with_a_real_meal(self):
        day = date(2031, 5, 5)
        self._real_meal(day)
        allowance = self.env['hr.expense'].create({
            'name': 'IGD à la main', 'employee_id': self.employee.id, 'product_id': self.meal.id, 'date': day})
        for state in ('submitted', 'approved'):
            with self.assertRaisesRegex(UserError, 'repas au réel'):
                allowance.write({'approval_state': state})

    def test_a_real_meal_is_not_approved_over_an_approved_meal_allowance(self):
        day = date(2031, 5, 6)
        allowance = self.env['hr.expense'].create({
            'name': 'IGD à la main', 'employee_id': self.employee.id, 'product_id': self.meal.id, 'date': day})
        allowance.write({'approval_state': 'approved'})
        meal = self._real_meal(day)
        with self.assertRaisesRegex(UserError, 'indemnité repas'):
            meal.write({'approval_state': 'submitted'})
        allowance.write({'approval_state': 'refused'})
        meal.write({'approval_state': 'submitted'})

    def test_generating_again_replaces_the_drafts(self):
        first = self._generated()
        again = self._generated()
        self.assertEqual(len(first), len(again))
        self.assertFalse(first.exists() & again - again)


    def test_missions_without_budget_get_nothing_and_say_so(self):
        self.project_a.igd_monthly_budget = 0.0
        wizard = self.env['mission.igd.wizard'].create({
            'employee_ids': [(6, 0, self.employee.ids)], 'report_month': '5', 'report_year': '2031'})
        wizard.action_generate()
        self.assertEqual(wizard.state, 'done')
        self.assertFalse(wizard.created_expense_ids)
        self.assertTrue(wizard.result)

    def test_a_month_without_presence_says_why_and_links_to_the_entries(self):
        wizard = self.env['mission.igd.wizard'].create({
            'employee_ids': [(6, 0, self.employee.ids)], 'report_month': '8', 'report_year': '2031'})
        wizard.action_generate()
        self.assertEqual(wizard.state, 'done')
        self.assertIn("aucune journée", wizard.result)
        self.assertEqual(wizard.missing_employee_ids, self.employee)
        action = wizard.action_open_entries()
        self.assertEqual(action['context']['mission_scale'], 'month')
        self.assertEqual(action['context']['initial_date'], '2031-08-01 00:00:00')

    def test_the_wizard_reports_what_was_created(self):
        wizard = self.env['mission.igd.wizard'].create({
            'employee_ids': [(6, 0, self.employee.ids)], 'report_month': '5', 'report_year': '2031'})
        wizard.action_generate()
        self.assertEqual(len(wizard.created_expense_ids), 11)
        self.assertIn("9 IGD logement et 2 IGD repas", wizard.result)
        self.assertIn("au titre du mois", wizard.result)
        self.assertEqual(wizard.action_open_expenses()['domain'], [('id', 'in', wizard.created_expense_ids.ids)])

    def test_the_expat_category_counts_as_igd(self):
        expat = self.env['product.product'].create({'name': 'Forfait expat test', 'can_be_expensed': True})
        self.company.igd_expat_product_id = expat
        self.assertIn(expat.id, self.env['product.product']._igd_product_ids())

    def test_the_igd_filter_keeps_only_igd(self):
        Expense = self.env['hr.expense']
        igd = Expense.create({'name': 'IGD', 'employee_id': self.employee.id, 'product_id': self.lodging.id,
                              'date': date(2031, 5, 5), 'total_amount_currency': 48.3})
        other = Expense.create({'name': 'Repas', 'employee_id': self.employee.id, 'product_id': self.real_meal.id,
                                'date': date(2031, 5, 5), 'total_amount_currency': 20.0})
        both = igd | other
        for domain in ([('product_id.igd_category', '=', True)], [('product_id.igd_category', 'in', [True])],
                       [('product_id.igd_category', '!=', False)]):
            self.assertEqual(Expense.search(domain + [('id', 'in', both.ids)]), igd, domain)
        for domain in ([('product_id.igd_category', '=', False)], [('product_id.igd_category', 'not in', [True])],
                       [('product_id.igd_category', '!=', True)]):
            self.assertEqual(Expense.search(domain + [('id', 'in', both.ids)]), other, domain)

    def test_a_month_without_any_igd_is_not_caught_up(self):
        # April has presence on the mission but no IGD was ever entered for it: nothing to catch up.
        self._entry(self.project_a, '2031-04-07', '2031-04-11')
        meals = self._generated().filtered(lambda e: e.product_id == self.meal)
        self.assertEqual(len(meals), 2, "one month due only")

    def test_a_month_with_igd_but_no_report_counts_for_the_catch_up(self):
        # April has presence and one IGD entered, nobody opened its report: the rest is due in May.
        self._entry(self.project_a, '2031-04-07', '2031-04-11')
        self.env['hr.expense'].create({
            'name': 'IGD', 'employee_id': self.employee.id, 'product_id': self.lodging.id,
            'date': date(2031, 4, 7), 'project_id': self.project_a.id})
        meals = self._generated().filtered(lambda e: e.product_id == self.meal)
        self.assertEqual(len(meals), 9, "two months due: meals on every day of presence")

    def test_a_surplus_of_the_previous_months_is_deducted_and_said(self):
        # April got more than the monthly amount: May gets less, and the summary says why.
        self._entry(self.project_a, '2031-04-07', '2031-04-11')
        self.env['hr.expense'].create({
            'name': 'IGD', 'employee_id': self.employee.id, 'product_id': self.lodging.id,
            'date': date(2031, 4, 7), 'quantity': 13, 'project_id': self.project_a.id})
        wizard = self.env['mission.igd.wizard'].create({
            'employee_ids': [(6, 0, self.employee.ids)], 'report_month': '5', 'report_year': '2031'})
        wizard.action_generate()
        self.assertLess(sum(wizard.created_expense_ids.mapped('total_amount')), 500.0)
        self.assertIn("excédent des mois précédents", wizard.result)

    def test_lodging_on_calendar_days_when_the_mission_says_so(self):
        """Mission du 5 au 16 mai 2031 : le logement couvre aussi les week-ends,
        le 8 mai férié et les congés ; les repas restent sur les journées saisies."""
        self.project_a.write({'igd_lodging_basis': 'calendar', 'igd_monthly_budget': 1000.0})
        expenses = self._generated()
        lodging = expenses.filtered(lambda e: e.product_id == self.lodging)
        meals = expenses.filtered(lambda e: e.product_id == self.meal)
        self.assertEqual(lodging.mapped('date'), [date(2031, 5, day) for day in range(5, 17)])
        self.assertEqual(len(meals), 9, "les repas ne suivent que les journées saisies")
        self.assertFalse({date(2031, 5, 8), date(2031, 5, 10), date(2031, 5, 11)}
                         & set(meals.mapped('date')))

    def test_lodging_stays_on_worked_days_by_default(self):
        self.project_a.igd_monthly_budget = 1000.0
        lodging = self._generated().filtered(lambda e: e.product_id == self.lodging)
        self.assertEqual(len(lodging), 9)
        self.assertNotIn(date(2031, 5, 10), lodging.mapped('date'))

    def test_a_quota_adjustment_raises_the_month_and_is_not_taken_back(self):
        """500 € forcés sur mai : ils ne sont pas repris en juin comme une avance."""
        self.env['mission.igd.adjustment'].create({
            'project_id': self.project_a.id, 'employee_id': self.employee.id,
            'month': date(2031, 5, 31), 'amount': 500.0, 'reason': "Rattrapage"})
        may = self._generated()
        self.assertGreater(sum(may.mapped('total_amount')), 500.0,
                           "le quota du mois passe de 500 à 1000")
        self._entry(self.project_a, '2031-06-02', '2031-06-13')
        self.env['mission.igd.wizard'].create({
            'employee_ids': [(6, 0, self.employee.ids)],
            'report_month': '6', 'report_year': '2031'}).action_generate()
        june = self.env['hr.expense'].search([
            ('employee_id', '=', self.employee.id), ('igd_generated', '=', True),
            ('date', '>=', date(2031, 6, 1))])
        self.assertTrue(june, "juin garde son quota malgré le mois précédent renforcé")

    def test_meals_on_calendar_days_when_the_mission_says_so(self):
        """Les repas suivent leur propre base : calendaire ici, logement laissé aux journées saisies."""
        self.project_a.write({'igd_meal_basis': 'calendar', 'igd_monthly_budget': 1000.0})
        expenses = self._generated()
        lodging = expenses.filtered(lambda e: e.product_id == self.lodging)
        meals = expenses.filtered(lambda e: e.product_id == self.meal)
        self.assertEqual(len(lodging), 9, "le logement reste sur les journées saisies")
        self.assertEqual(meals.mapped('date'), [date(2031, 5, day) for day in range(5, 17)])

    def test_an_adjusted_month_without_entries_is_not_an_advance(self):
        """Un mois sans journée saisie mais doté d'un ajustement donne droit à son montant :
        ce qui y a été versé n'est pas repris le mois suivant comme un excédent."""
        self.project_a.igd_monthly_budget = 500.0
        # Avril 2031 : aucune journée saisie, 6 IGD logement versées à la main
        # (289,80 €) alors que le mois donne droit à 500 €.
        self.env['hr.expense'].create({
            'name': 'IGD logement avril', 'employee_id': self.employee.id,
            'product_id': self.lodging.id, 'date': date(2031, 4, 15), 'quantity': 6,
            'project_id': self.project_a.id})
        self.env['mission.igd.adjustment'].create({
            'project_id': self.project_a.id, 'employee_id': self.employee.id,
            'month': date(2031, 4, 1), 'amount': 500.0, 'reason': "Congés, logement dû"})
        wizard = self.env['mission.igd.wizard'].create({
            'employee_ids': [(6, 0, self.employee.ids)], 'report_month': '5', 'report_year': '2031'})
        wizard.action_generate()
        self.assertNotIn("Excédent", wizard.result, wizard.result)
        self.assertIn("de rattrapage", wizard.result, wizard.result)
        # Mai couvre son propre quota et ce qu'avril a laissé, au lieu d'être amputé.
        created = self.env['hr.expense'].search([
            ('employee_id', '=', self.employee.id), ('igd_generated', '=', True)])
        self.assertGreater(sum(created.mapped('total_amount')), 500.0)

    def test_an_igd_expense_is_not_left_to_decide(self):
        """Les IGD ne sont jamais refacturées : « Non », pas « À décider » (avec expense_scan)."""
        if 'reinvoice_mode' not in self.env['hr.expense']._fields:
            self.skipTest("expense_scan is not installed: no re-invoicing choice")
        company = self.env.company
        product = company.igd_lodging_product_id
        self.assertTrue(product)
        employee = self.env['hr.employee'].create({'name': 'IGD sans choix', 'company_id': company.id})
        other = self.env['product.product'].create({'name': 'Autre frais', 'can_be_expensed': True})
        project = self.env['project.project'].create({'name': 'Projet sans choix'})
        values = {'employee_id': employee.id, 'project_id': project.id, 'total_amount_currency': 10.0}
        igd = self.env['hr.expense'].create(dict(values, name='IGD', product_id=product.id, reinvoice_mode='todo'))
        self.assertEqual(igd.reinvoice_mode, 'none')
        plain = self.env['hr.expense'].create(dict(values, name='Autre', product_id=other.id, reinvoice_mode='todo'))
        self.assertEqual(plain.reinvoice_mode, 'todo', "only IGD products are settled for the user")
        plain.write({'product_id': product.id})
        self.assertEqual(plain.reinvoice_mode, 'none')

    def test_an_allowance_entered_by_hand_carries_no_tax(self):
        tax = self.env['account.tax'].create({'name': 'TVA achat test', 'amount': 20.0, 'type_tax_use': 'purchase'})
        other = self.env['product.product'].create({'name': 'Péage test', 'can_be_expensed': True})
        (self.meal | other).supplier_taxes_id = tax
        vals = {'name': 'Saisie', 'employee_id': self.employee.id, 'date': date(2031, 5, 5)}
        manual = self.env['hr.expense'].create(dict(vals, product_id=self.meal.id))
        self.assertFalse(manual.tax_ids)
        moved = self.env['hr.expense'].create(dict(vals, product_id=other.id, total_amount_currency=36.0))
        self.assertEqual(moved.tax_ids, tax)
        if 'scan_tax_amount' in moved._fields:
            moved.scan_tax_amount = 2.0
        moved.product_id = self.meal
        self.assertFalse(moved.tax_ids)
        self.assertAlmostEqual(moved.tax_amount, 0.0)
        if 'scan_tax_amount' in moved._fields:
            self.assertAlmostEqual(moved.scan_tax_amount, 0.0)
