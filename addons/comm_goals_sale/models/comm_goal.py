# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.misc import formatLang

SALES_KINDS = ('sales_value', 'sales_orders')


class CommGoalMeasure(models.Model):
    _inherit = 'comm.goal.measure'

    product_id = fields.Many2one('product.product', 'Product', ondelete='restrict',
                                 help="The product whose sales are counted.")

    @api.model
    def _catalogue(self):
        return super()._catalogue() + [
            {'key': 'sales_value', 'label': _("Sales of a product (value)"), 'models': ['sale.order.line'],
             'hint': _("Value, tax included, of confirmed orders for the product dated in the period."),
             'count': '_count_sales_value'},
            {'key': 'sales_orders', 'label': _("Sales of a product (orders)"), 'models': ['sale.order.line'],
             'hint': _("Confirmed orders that include the product, dated in the period."),
             'count': '_count_sales_orders'},
        ]

    @api.constrains('kind', 'product_id')
    def _check_product(self):
        for measure in self:
            if measure.kind in SALES_KINDS and not measure.product_id:
                raise ValidationError(_("Choose the product whose sales \"%s\" should count.", measure.name))

    def _sales_name(self, kind, product):
        return (_("Sales of %s") if kind == 'sales_value' else _("Orders for %s")) % product.display_name

    @api.onchange('kind', 'product_id')
    def _onchange_sales_name(self):
        if self.kind in SALES_KINDS and self.product_id:
            self.name = self._sales_name(self.kind, self.product_id)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') and vals.get('kind') in SALES_KINDS and vals.get('product_id'):
                vals['name'] = self._sales_name(vals['kind'], self.env['product.product'].browse(vals['product_id']))
        return super().create(vals_list)

    def write(self, vals):
        res = super().write(vals)
        if 'product_id' in vals and 'frozen' not in vals:
            self.filtered('frozen').write({'frozen': False})
            self.goal_id._freeze_finished()
        return res

    def _sales_domain(self, start, end):
        return [('product_id', '=', self.product_id.id), ('order_id.state', 'in', ('sale', 'done')),
                ('order_id.date_order', '>=', start), ('order_id.date_order', '<', end)]

    def _count_sales_value(self, start, end):
        [(total,)] = self.env['sale.order.line']._read_group(self._sales_domain(start, end), [], ['price_total:sum'])
        return total or 0.0, []

    def _count_sales_orders(self, start, end):
        return len(self.env['sale.order.line']._read_group(self._sales_domain(start, end), ['order_id'])), []

    def _per_unit(self):
        return self.kind != 'sales_value' and super()._per_unit()

    def _fmt_value(self, value):
        if self.kind == 'sales_value':
            return formatLang(self.env, value, currency_obj=self.env.company.currency_id)
        return super()._fmt_value(value)
