import calendar
from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz
from dateutil.relativedelta import relativedelta
from odoo import api, fields, models
from odoo.tools import float_round

POS_VALID_STATES = ('paid', 'done', 'invoiced')
SALE_VALID_STATES = ('sale',)
COVERAGE_PERIOD_DAYS = 30
SEASONAL_WEIGHTS = {'month': 0.5, 'year': 0.3, 'recent': 0.2}
NON_SEASONAL_WEIGHTS = {'year': 0.75, 'recent': 0.25}


class ProductProduct(models.Model):
    _inherit = 'product.product'

    dashboard_avg_daily_sales = fields.Float(
        string='Ventas Diarias Promedio (30d)',
        compute='_compute_dashboard_coverage',
        digits=(16, 2),
    )
    dashboard_days_of_stock = fields.Float(
        string='Días de Stock',
        compute='_compute_dashboard_coverage',
        digits=(16, 1),
    )
    dashboard_suggested_order = fields.Float(
        string='Sugerencia de Pedido (30d)',
        compute='_compute_dashboard_coverage',
        digits=(16, 2),
    )
    dashboard_seasonal_daily_sales = fields.Float(
        string='Promedio Diario Estacional',
        compute='_compute_dashboard_coverage',
        digits=(16, 2),
    )
    dashboard_suggested_order_seasonal = fields.Float(
        string='Sugerencia Estacional (30d)',
        compute='_compute_dashboard_coverage',
        digits=(16, 2),
    )

    @api.depends('qty_available', 'incoming_qty', 'uom_id.rounding')
    @api.depends_context(
        'uid', 'allowed_company_ids', 'location', 'warehouse_id', 'tz',
        'lot_id', 'owner_id', 'package_id', 'from_date', 'to_date',
    )
    def _compute_dashboard_coverage(self):
        if not self:
            return

        end_dt = fields.Datetime.now()
        start_dt = end_dt - timedelta(days=COVERAGE_PERIOD_DAYS)
        qty_sold_by_product = dict.fromkeys(self.ids, 0.0)

        pos_lines = self.env['pos.order.line']
        if pos_lines.has_access('read'):
            domain = [
                ('order_id.state', 'in', POS_VALID_STATES),
                ('order_id.date_order', '>=', start_dt),
                ('order_id.date_order', '<=', end_dt),
                ('product_id', 'in', self.ids),
            ]
            line_domains = (
                (
                    (domain + [('refunded_orderline_id', '=', False)], 1),
                    (domain + [('refunded_orderline_id', '!=', False)], -1),
                )
                if 'refunded_orderline_id' in pos_lines._fields
                else ((domain, 1),)
            )
            for line_domain, sign in line_domains:
                groups = pos_lines._read_group(
                    line_domain,
                    groupby=['product_id'],
                    aggregates=['qty:sum'],
                )
                for product, qty in groups:
                    if product:
                        amount = abs(qty or 0.0) if sign < 0 else qty or 0.0
                        qty_sold_by_product[product.id] += sign * amount

        sale_lines = self.env['sale.order.line']
        if sale_lines.has_access('read'):
            groups = sale_lines._read_group(
                [
                    ('order_id.state', 'in', SALE_VALID_STATES),
                    ('order_id.date_order', '>=', start_dt),
                    ('order_id.date_order', '<=', end_dt),
                    ('product_id', 'in', self.ids),
                ],
                groupby=['product_id', 'product_uom_id'],
                aggregates=['product_uom_qty:sum'],
            )
            for product, uom, qty in groups:
                if product and uom:
                    qty_sold_by_product[product.id] += uom._compute_quantity(
                        qty or 0.0, product.uom_id, round=False,
                    )

        seasonal_daily_sales = self._get_seasonal_daily_sales(
            self.ids,
            qty_sold_by_product,
        )
        forecast_products = self.with_context(
            from_date=False,
            to_date=end_dt + timedelta(days=COVERAGE_PERIOD_DAYS),
        )
        incoming_by_product = {
            product.id: product.incoming_qty for product in forecast_products
        }
        for product in self:
            avg_daily_sales = (
                max(qty_sold_by_product[product.id], 0.0) / COVERAGE_PERIOD_DAYS
            )
            qty_available = product.qty_available
            seasonal_rate = seasonal_daily_sales[product.id]
            product.dashboard_avg_daily_sales = avg_daily_sales
            product.dashboard_seasonal_daily_sales = seasonal_rate
            product.dashboard_days_of_stock = (
                round(max(qty_available, 0.0) / avg_daily_sales, 1)
                if avg_daily_sales > 0
                else 0.0
            )
            supply_qty = qty_available + incoming_by_product[product.id]
            product.dashboard_suggested_order = float_round(
                max(0.0, avg_daily_sales * COVERAGE_PERIOD_DAYS - supply_qty),
                precision_rounding=product.uom_id.rounding,
                rounding_method='UP',
            )
            product.dashboard_suggested_order_seasonal = float_round(
                max(0.0, seasonal_rate * COVERAGE_PERIOD_DAYS - supply_qty),
                precision_rounding=product.uom_id.rounding,
                rounding_method='UP',
            )

    def _get_seasonal_daily_sales(self, product_ids, recent_qty_by_product):
        """Blend the comparable period, annual baseline, and recent trend."""
        today = fields.Date.context_today(self)
        current_month = today.replace(day=1)
        history_start = current_month - relativedelta(months=12)
        last_complete_month = current_month - relativedelta(months=1)
        forecast_end = today + timedelta(days=COVERAGE_PERIOD_DAYS)

        try:
            timezone = pytz.timezone(self.env.user.tz or 'UTC')
        except pytz.UnknownTimeZoneError:
            timezone = pytz.UTC

        def to_utc_boundary(day):
            local = timezone.localize(datetime.combine(day, time.min))
            return local.astimezone(pytz.UTC).replace(tzinfo=None)

        start_dt = to_utc_boundary(history_start)
        end_dt = to_utc_boundary(current_month)
        monthly_qty = defaultdict(lambda: defaultdict(float))
        observed_months = defaultdict(set)

        for model_name, states, qty_field in (
            ('pos.order.line', POS_VALID_STATES, 'qty'),
            ('sale.order.line', SALE_VALID_STATES, 'product_uom_qty'),
        ):
            lines = self.env[model_name]
            if not lines.has_access('read'):
                continue
            base_domain = [
                ('order_id.state', 'in', states),
                ('order_id.date_order', '>=', start_dt),
                ('order_id.date_order', '<', end_dt),
                ('product_id', 'in', product_ids),
            ]
            has_refund_link = (
                model_name == 'pos.order.line'
                and 'refunded_orderline_id' in lines._fields
            )
            line_domains = (
                (
                    (base_domain + [('refunded_orderline_id', '=', False)], 1),
                    (base_domain + [('refunded_orderline_id', '!=', False)], -1),
                )
                if has_refund_link
                else ((base_domain, 1),)
            )
            for domain, sign in line_domains:
                groupby = ['product_id', 'order_id']
                if model_name == 'sale.order.line':
                    groupby.append('product_uom_id')
                groups = lines._read_group(
                    domain,
                    groupby=groupby,
                    aggregates=[f'{qty_field}:sum'],
                )
                order_ids = {
                    group[1].id
                    for group in groups
                    if group[0] and group[1]
                }
                orders = self.env['pos.order' if model_name == 'pos.order.line' else 'sale.order'].browse(
                    list(order_ids)
                )
                orders.fetch(['date_order'])
                dates_by_order = {order.id: order.date_order for order in orders}

                for group in groups:
                    product, order = group[:2]
                    qty = group[-1]
                    if model_name == 'sale.order.line' and product and group[2]:
                        qty = group[2]._compute_quantity(
                            qty or 0.0, product.uom_id, round=False,
                        )
                    order_date = dates_by_order.get(order.id) if order else None
                    if not product or not order_date:
                        continue
                    local_date = fields.Datetime.context_timestamp(self, order_date).date()
                    month = (local_date.year, local_date.month)
                    amount = abs(qty or 0.0) if sign < 0 else qty or 0.0
                    monthly_qty[product.id][month] += sign * amount
                    observed_months[product.id].add(month)

        seasonal_daily_by_product = {}
        for product_id in product_ids:
            months = observed_months[product_id]
            if not months:
                seasonal_daily_by_product[product_id] = (
                    max(recent_qty_by_product[product_id], 0.0) / COVERAGE_PERIOD_DAYS
                )
                continue

            history_months = list(self._month_range(
                min(months),
                (last_complete_month.year, last_complete_month.month),
            ))
            annual_days = sum(
                calendar.monthrange(year, month)[1]
                for year, month in history_months
            )
            annual_qty = sum(
                monthly_qty[product_id].get(month, 0.0)
                for month in history_months
            )
            annual_rate = max(annual_qty, 0.0) / annual_days if annual_days else 0.0
            recent_rate = max(recent_qty_by_product[product_id], 0.0) / COVERAGE_PERIOD_DAYS

            comparable_demand = 0.0
            has_comparable_month = False
            cursor = today
            while cursor < forecast_end:
                next_month = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
                segment_end = min(next_month, forecast_end)
                segment_days = (segment_end - cursor).days
                comparable_key = (cursor.year - 1, cursor.month)
                if comparable_key in history_months:
                    comparable_days = calendar.monthrange(*comparable_key)[1]
                    comparable_rate = max(
                        monthly_qty[product_id][comparable_key],
                        0.0,
                    ) / comparable_days
                    has_comparable_month = True
                else:
                    comparable_rate = annual_rate
                comparable_demand += comparable_rate * segment_days
                cursor = segment_end

            if has_comparable_month:
                comparable_rate = comparable_demand / COVERAGE_PERIOD_DAYS
                forecast_rate = (
                    comparable_rate * SEASONAL_WEIGHTS['month']
                    + annual_rate * SEASONAL_WEIGHTS['year']
                    + recent_rate * SEASONAL_WEIGHTS['recent']
                )
            else:
                forecast_rate = (
                    annual_rate * NON_SEASONAL_WEIGHTS['year']
                    + recent_rate * NON_SEASONAL_WEIGHTS['recent']
                )
            seasonal_daily_by_product[product_id] = forecast_rate

        return seasonal_daily_by_product

    @staticmethod
    def _month_range(start_month, end_month):
        year, month = start_month
        while (year, month) <= end_month:
            yield year, month
            month += 1
            if month > 12:
                year += 1
                month = 1


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    dashboard_avg_daily_sales = fields.Float(
        string='Ventas Diarias Promedio (30d)',
        compute='_compute_dashboard_coverage_template',
        digits=(16, 2),
    )
    dashboard_days_of_stock = fields.Float(
        string='Días de Stock',
        compute='_compute_dashboard_coverage_template',
        digits=(16, 1),
    )
    dashboard_suggested_order = fields.Float(
        string='Sugerencia de Pedido (30d)',
        compute='_compute_dashboard_coverage_template',
        digits=(16, 2),
    )
    dashboard_seasonal_daily_sales = fields.Float(
        string='Promedio Diario Estacional',
        compute='_compute_dashboard_coverage_template',
        digits=(16, 2),
    )
    dashboard_suggested_order_seasonal = fields.Float(
        string='Sugerencia Estacional (30d)',
        compute='_compute_dashboard_coverage_template',
        digits=(16, 2),
    )

    @api.depends(
        'product_variant_ids.dashboard_avg_daily_sales',
        'product_variant_ids.dashboard_seasonal_daily_sales',
        'product_variant_ids.qty_available',
        'product_variant_ids.dashboard_suggested_order',
        'product_variant_ids.dashboard_suggested_order_seasonal',
    )
    @api.depends_context(
        'uid', 'allowed_company_ids', 'location', 'warehouse_id', 'tz',
        'lot_id', 'owner_id', 'package_id', 'from_date', 'to_date',
    )
    def _compute_dashboard_coverage_template(self):
        for template in self:
            variants = template.product_variant_ids
            avg_daily_sales = sum(variants.mapped('dashboard_avg_daily_sales'))
            seasonal_daily_sales = sum(
                variants.mapped('dashboard_seasonal_daily_sales')
            )
            qty_available = sum(variants.mapped('qty_available'))
            template.dashboard_avg_daily_sales = avg_daily_sales
            template.dashboard_seasonal_daily_sales = seasonal_daily_sales
            template.dashboard_days_of_stock = (
                round(max(qty_available, 0.0) / avg_daily_sales, 1)
                if avg_daily_sales > 0
                else 0.0
            )
            template.dashboard_suggested_order = sum(
                variants.mapped('dashboard_suggested_order')
            )
            template.dashboard_suggested_order_seasonal = sum(
                variants.mapped('dashboard_suggested_order_seasonal')
            )
