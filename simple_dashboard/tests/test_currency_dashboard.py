from datetime import timedelta

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install')
class TestCurrencyDashboard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.usd = cls.env.ref('base.USD')
        cls.eur = cls.env.ref('base.EUR')
        cls.eur.active = True
        cls.company = cls.env['res.company'].create({
            'name': 'Dashboard USD tests', 'currency_id': cls.usd.id})
        cls.other = cls.env['res.company'].create({
            'name': 'Dashboard EUR tests', 'currency_id': cls.eur.id})
        cls.env = cls.env(context=dict(cls.env.context,
            allowed_company_ids=[cls.company.id, cls.other.id]))
        cls.env['account.chart.template'].try_loading('generic_coa', cls.company, install_demo=False)
        cls.user = new_test_user(cls.env, login='dashboard_currency_test',
            groups='base.group_user,sales_team.group_sale_manager,stock.group_stock_manager,'
                   'purchase.group_purchase_manager,account.group_account_manager,point_of_sale.group_pos_manager',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id, cls.other.id])], tz='UTC')
        cls.dashboard = cls.env['simple.dashboard'].with_user(cls.user)
        cls.partner = cls.env['res.partner'].create({'name': 'Currency customer and supplier'})
        cls.product = cls.env['product.product'].create({
            'name': 'Currency test product', 'type': 'consu', 'is_storable': True,
            'categ_id': cls.env['product.category'].create({'name': 'Currency category'}).id,
            'standard_price': 2, 'taxes_id': [Command.clear()],
            'supplier_taxes_id': [Command.clear()]})
        cls.today = fields.Date.today()
        cls.start = fields.Datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
        cls.pricelists = {}
        for currency in (cls.usd, cls.eur):
            cls.pricelists[currency.id] = cls.env['product.pricelist'].create({
                'name': currency.name + ' test', 'currency_id': currency.id, 'company_id': False})
        cls.sales = cls.env['sale.order']
        for company, currency, amount in ((cls.company, cls.usd, 40),
                                          (cls.company, cls.eur, 10),
                                          (cls.other, cls.eur, 7)):
            order = cls.env['sale.order'].with_company(company).create({
                'partner_id': cls.partner.id, 'company_id': company.id,
                'pricelist_id': cls.pricelists[currency.id].id, 'date_order': cls.start,
                'order_line': [Command.create({'product_id': cls.product.id,
                    'product_uom_qty': 1, 'price_unit': amount, 'purchase_price': 2,
                    'tax_ids': [Command.clear()]})]})
            order.write({'state': 'sale'})
            cls.sales |= order
        cls.purchases = cls.env['purchase.order']
        for currency, amount in ((cls.usd, 60), (cls.eur, 30)):
            order = cls.env['purchase.order'].create({
                'partner_id': cls.partner.id, 'company_id': cls.company.id,
                'currency_id': currency.id, 'date_order': cls.start,
                'order_line': [Command.create({'product_id': cls.product.id,
                    'product_qty': 1, 'price_unit': amount, 'date_planned': cls.start,
                    'tax_ids': [Command.clear()]})]})
            order.button_confirm()
            cls.purchases |= order
        cls.config = cls.env['pos.config'].create({'name': 'Currency POS', 'company_id': cls.company.id})
        cls.session = cls.env['pos.session'].create({'config_id': cls.config.id})
        cls.pos_order = cls.env['pos.order'].create({
            'session_id': cls.session.id, 'partner_id': cls.partner.id,
            'date_order': cls.start, 'amount_total': 12, 'amount_tax': 0,
            'amount_paid': 12, 'amount_return': 0,
            'lines': [Command.create({'product_id': cls.product.id, 'qty': 1,
                'price_unit': 12, 'price_subtotal': 12, 'price_subtotal_incl': 12,
                'tax_ids': [Command.clear()]})]})
        cls.pos_order.write({'state': 'paid'})

    def data(self, currency=None, dashboard=None):
        model = self.dashboard if dashboard is None else dashboard
        result = model.get_dashboard_data(
            str(self.today), str(self.today), currency.id if currency else None)
        self.assertNotIn('error', result, result)
        return result

    def test_currency_separates_sales_charts_and_counts(self):
        for currency, total, transactions in ((self.usd, 52, 2), (self.eur, 17, 2)):
            data = self.data(currency)
            self.assertEqual(data['currency_id'], currency.id)
            self.assertEqual(data['summary_data']['kpis']['sales']['value'], total)
            self.assertEqual(data['summary_data']['kpis']['transactions']['value'], transactions)
            for key in ('top_products', 'categories', 'daily_sales'):
                self.assertAlmostEqual(sum(row['amount'] for row in data['summary_data'][key]), total)
            self.assertAlmostEqual(sum(row['amount'] for row in data['sales_data']['top_customers']), total)
            self.assertEqual(len(data['summary_data']['latest_sales']), transactions)

    def test_pos_only_charts_exclude_other_currencies(self):
        euro = self.data(self.eur)['sales_data']
        self.assertFalse(euro['cashiers'])
        self.assertFalse(euro['hours'])
        self.assertFalse(euro['payments'])
        dollar = self.data(self.usd)['sales_data']
        self.assertEqual(sum(row['amount'] for row in dollar['cashiers']), 12)
        self.assertEqual(sum(row['amount'] for row in dollar['hours']), 12)

    def test_purchases_follow_document_currency(self):
        for currency, amount in ((self.usd, 60), (self.eur, 30)):
            inventory = self.data(currency)['inventory_data']
            self.assertEqual(inventory['purchases_in_transit'], amount)
            self.assertEqual(sum(row['amount'] for row in inventory['vendor_purchases']), amount)

    def test_company_access_remains_enforced(self):
        restricted = self.dashboard.with_context(allowed_company_ids=[self.company.id])
        self.assertEqual(self.data(self.eur, restricted)['summary_data']['kpis']['sales']['value'], 10)

    def test_default_currency_and_invalid_selection(self):
        self.assertEqual(self.data()['currency_id'], self.usd.id)
        for invalid in (True, 'USD', -1, 999999):
            self.assertIn('error', self.dashboard.get_dashboard_data(str(self.today), str(self.today), invalid))
        public = self.dashboard.with_user(self.env.ref('base.public_user'))
        self.assertIn('error', public.get_dashboard_data(str(self.today), str(self.today), self.eur.id))

    def test_inventory_value_uses_each_company_cost_without_conversion(self):
        for company, cost, quantity in ((self.company, 2, 3), (self.other, 7, 5)):
            self.product.with_company(company).standard_price = cost
            location = self.env['stock.location'].create({
                'name': 'Currency stock ' + company.name, 'usage': 'internal',
                'company_id': company.id})
            self.env['stock.quant']._update_available_quantity(self.product, location, quantity)
        self.assertEqual(self.data(self.usd)['inventory_data']['inventory_value'], 6)
        self.assertEqual(self.data(self.eur)['inventory_data']['inventory_value'], 35)

    def test_margins_do_not_mix_company_cost_currencies(self):
        self.assertEqual(self.data(self.usd)['summary_data']['kpis']['gross_margin']['value'], 48)
        self.assertEqual(self.data(self.eur)['summary_data']['kpis']['gross_margin']['value'], 13)

    def test_currency_metadata_and_unused_currency_rejection(self):
        data = self.data(self.eur)
        choices = {item['id']: item for item in data['currencies']}
        self.assertEqual(choices[self.eur.id]['symbol'], self.eur.symbol)
        self.assertEqual(choices[self.eur.id]['decimal_places'], self.eur.decimal_places)
        self.assertIn('error', self.dashboard.get_dashboard_data(
            str(self.today), str(self.today), self.env.ref('base.GBP').id))

    def test_three_decimal_currency_preserves_chart_amounts(self):
        currency = self.env.ref('base.KWD')
        currency.write({'active': True, 'rounding': 0.001})
        pricelist = self.env['product.pricelist'].create({
            'name': 'KWD precision', 'currency_id': currency.id, 'company_id': False})
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'pricelist_id': pricelist.id,
            'date_order': self.start, 'order_line': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': 1,
                'price_unit': 1.234, 'tax_ids': [Command.clear()]})]})
        order.write({'state': 'sale'})
        data = self.data(currency)
        self.assertEqual(data['summary_data']['kpis']['sales']['value'], 1.234)
        self.assertEqual(sum(row['amount'] for row in data['summary_data']['daily_sales']), 1.234)
        self.assertEqual(sum(row['amount'] for row in data['sales_data']['top_customers']), 1.234)

    def test_previous_period_is_filtered_too(self):
        self.sales.write({'date_order': self.start - timedelta(days=1)})
        self.assertEqual(self.data(self.eur)['summary_data']['kpis']['sales']['previous'], 17)
        self.assertEqual(self.data(self.usd)['summary_data']['kpis']['sales']['previous'], 40)

    def test_receivables_use_native_amount_and_refund_sign(self):
        journal = self.env['account.journal'].search([
            ('company_id', '=', self.company.id), ('type', '=', 'sale')], limit=1)
        account = self.env['account.account'].search([
            ('company_ids', 'in', self.company.id), ('account_type', '=', 'income')], limit=1)
        for currency, kind, amount in ((self.eur, 'out_invoice', 20),
                                       (self.eur, 'out_refund', 5),
                                       (self.usd, 'out_invoice', 40)):
            move = self.env['account.move'].create({
                'move_type': kind, 'partner_id': self.partner.id, 'journal_id': journal.id,
                'currency_id': currency.id, 'invoice_date': self.today,
                'invoice_line_ids': [Command.create({'name': 'Currency balance',
                    'account_id': account.id, 'quantity': 1, 'price_unit': amount,
                    'tax_ids': [Command.clear()]})]})
            move.action_post()
        self.assertEqual(self.data(self.eur)['inventory_data']['receivables'], 15)
        self.assertEqual(self.data(self.usd)['inventory_data']['receivables'], 40)
