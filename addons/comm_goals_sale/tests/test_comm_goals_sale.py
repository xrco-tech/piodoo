# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestCommGoalsSale(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = cls.env['comm.goal']._today()
        cls.partner = cls.env['res.partner'].create({'name': 'Zzg Buyer'})
        cls.bundle = cls.env['product.product'].create({'name': 'Zzg Summer Bundle', 'list_price': 300.0, 'taxes_id': False})
        cls.other = cls.env['product.product'].create({'name': 'Zzg Other', 'list_price': 50.0, 'taxes_id': False})

    def _order(self, product, qty, confirm=True, days_ago=0):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [(0, 0, {'product_id': product.id, 'product_uom_qty': qty, 'price_unit': product.list_price})]})
        if confirm:
            order.action_confirm()
        if days_ago:
            order.date_order = fields.Datetime.now() - timedelta(days=days_ago)
        return order

    def _goal(self, measures):
        return self.env['comm.goal'].create({
            'name': 'Zzg sales goal', 'date_start': self.today - timedelta(days=2), 'date_end': self.today + timedelta(days=5),
            'measure_ids': [(0, 0, vals) for vals in measures]})

    def test_counts_confirmed_orders_for_the_product_in_the_period(self):
        self._order(self.bundle, 2)
        self._order(self.bundle, 1)
        self._order(self.bundle, 5, confirm=False)      # a quotation does not count
        self._order(self.other, 4)                      # another product
        self._order(self.bundle, 3, days_ago=10)        # before the period
        goal = self._goal([{'kind': 'sales_value', 'product_id': self.bundle.id, 'target': 1800},
                           {'kind': 'sales_orders', 'product_id': self.bundle.id, 'target': 4}])
        value, orders = goal.measure_ids
        self.assertEqual(value.value, 900.0)
        self.assertEqual((value.name, orders.name), ('Sales of Zzg Summer Bundle', 'Orders for Zzg Summer Bundle'))
        self.assertEqual(value.percent, 50.0)
        self.assertIn('900', value.value_label)
        self.assertIn(self.env.company.currency_id.symbol, value.value_label)
        self.assertEqual(orders.value, 2)
        self.assertEqual(orders.value_label, '2')

    def test_sales_measure_needs_a_product(self):
        with self.assertRaises(ValidationError):
            self._goal([{'kind': 'sales_value', 'target': 100}])

    def test_pick_list_offers_sales(self):
        keys = [key for key, _label in self.env['comm.goal.measure']._selection_kind()]
        self.assertIn('sales_value', keys)
        self.assertIn('sales_orders', keys)
