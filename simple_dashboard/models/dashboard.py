import logging
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

import pytz

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_compare

_logger = logging.getLogger(__name__)

POS_VALID_STATES = ('paid', 'done', 'invoiced')
SALE_VALID_STATES = ('sale',)
MAX_CATEGORIES = 8
TOP_PRODUCTS_LIMIT = 5
MAX_PERIOD_YEARS = 1
REORDER_LOOKBACK_DAYS = 30
REORDER_ALERTS_LIMIT = 5
LATEST_SALES_LIMIT = 5


def _weekday_reference(totals, history_start, history_end, observed_start,
                       target_start, target_end):
    """Scale weekday means to the selected period, including zero-sale days.

    End dates are exclusive for history and inclusive for the selected period.
    None indicates that at least one selected weekday has no history.
    """
    if observed_start is None:
        return None
    sample_counts = Counter()
    day = max(history_start, observed_start)
    while day < history_end:
        sample_counts[day.weekday()] += 1
        day += timedelta(days=1)
    target_counts = Counter()
    day = target_start
    while day <= target_end:
        target_counts[day.weekday()] += 1
        day += timedelta(days=1)
    if any(not sample_counts[weekday] for weekday in target_counts):
        return None
    reference = defaultdict(lambda: defaultdict(float))
    for (weekday, slot), values in totals.items():
        if weekday not in target_counts:
            continue
        scale = target_counts[weekday] / sample_counts[weekday]
        for metric, amount in values.items():
            reference[slot][metric] += amount * scale
    return reference


class SimpleDashboard(models.TransientModel):
    _name = 'simple.dashboard'
    _description = 'Simple Dashboard'

    @api.model
    def get_dashboard_data(self, date_from, date_to, currency_id=None):
        try:
            if not self.env.user.has_group('base.group_user'):
                raise AccessError(_("You are not allowed to access this dashboard."))
            start_date, end_date = self._parse_period(date_from, date_to)
            with self.env.cr.savepoint():
                currencies = self._available_currencies()
                selected_id = self.env.company.currency_id.id if currency_id is None else currency_id
                if (type(selected_id) is not int
                        or selected_id not in {item['id'] for item in currencies}):
                    raise ValidationError(_("Select an available currency."))
                dashboard = self.with_context(dashboard_currency_id=selected_id)
                result = dashboard._build_dashboard(start_date, end_date)
                result['currencies'] = currencies
                return result
        except UserError as exc:
            return {'error': str(exc)}
        except Exception as e:
            _logger.exception("Error computing simple dashboard")
            return {'error': _("The dashboard could not be loaded. Error: %s") % str(e)}

    @api.model
    def get_product_coverage(self, product_id):
        try:
            product = self.env['product.product'].browse(product_id)
            if not product.exists():
                return {'error': _("Product not found")}
            avg_daily_sales = product.dashboard_avg_daily_sales
            qty_available = product.qty_available
            if avg_daily_sales <= 0:
                days_left = _("N/A")
            else:
                days_left = round(qty_available / avg_daily_sales, 1)

            return {
                'product_name': product.display_name,
                'qty_available': qty_available,
                'avg_daily_sales': round(avg_daily_sales, 2),
                'days_left': days_left,
                'suggested_order': round(product.dashboard_suggested_order, 2),
                'suggested_order_seasonal': round(
                    product.dashboard_purchase_qty,
                    2,
                ),
                'uom': product.uom_id.name if product.uom_id else '',
            }
        except Exception as e:
            _logger.error("Error calculating product coverage: %s", e)
            return {'error': _("Could not calculate coverage: %s") % str(e)}

    @api.model
    def action_create_purchase_order(self, orderpoint_id):
        orderpoint = self.env['stock.warehouse.orderpoint'].browse(orderpoint_id).exists()
        if not orderpoint:
            raise UserError(_("The replenishment rule no longer exists."))
        orderpoint.check_access('read')
        self.env['purchase.order'].check_access('create')

        product = orderpoint.product_id
        target = max(orderpoint.product_max_qty, orderpoint.product_min_qty)
        qty = target - orderpoint.qty_forecast
        if qty <= 0:
            qty = 1.0

        context = {
            'default_order_line': [Command.create({'product_id': product.id, 'product_qty': qty})],
        }
        seller = product.seller_ids.filtered(lambda s: not s.product_id or s.product_id == product)[:1]
        if seller:
            context['default_partner_id'] = seller.partner_id.id
        return {
            'type': 'ir.actions.act_window',
            'name': _("Request for Quotation"),
            'res_model': 'purchase.order',
            'views': [[False, 'form']],
            'target': 'current',
            'context': context,
        }

    @api.model
    def _available_currencies(self):
        """Offer company currencies and currencies of documents the user can read."""
        ids = set(self.env.companies.currency_id.ids)
        for model_name in ('pos.order', 'sale.order', 'purchase.order', 'account.move'):
            if self._can_read(model_name):
                group_field = 'config_id' if model_name == 'pos.order' else 'currency_id'
                groups = self.env[model_name]._read_group(self._company_domain(), groupby=[group_field])
                for record, in groups:
                    currency = record.currency_id if model_name == 'pos.order' else record
                    if currency:
                        ids.add(currency.id)
        currencies = self.env['res.currency'].with_context(active_test=False).browse(sorted(ids))
        return [{'id': currency.id, 'name': currency.name, 'symbol': currency.symbol,
                 'position': currency.position, 'decimal_places': currency.decimal_places}
                for currency in currencies.sorted('name')]

    def _company_domain(self, path='company_id'):
        return [(path, 'in', self.env.companies.ids)]

    def _currency_domain(self, path='currency_id'):
        currency_id = self.env.context.get('dashboard_currency_id')
        parent = path.rsplit('.', 1)[0] + '.' if '.' in path else ''
        company_path = 'company_id' if parent == 'company_id.' else parent + 'company_id'
        return self._company_domain(company_path) + ([(path, '=', currency_id)] if currency_id else [])

    def _round_amount(self, amount):
        currency = self.env['res.currency'].browse(
            self.env.context.get('dashboard_currency_id') or self.env.company.currency_id.id)
        return currency.round(amount)

    @api.model
    def _build_dashboard(self, start_date, end_date):
        currency = self.env['res.currency'].browse(
            self.env.context.get('dashboard_currency_id') or self.env.company.currency_id.id)
        rnd = currency.round

        start_dt, end_dt = self._to_utc_bounds(start_date, end_date)
        span_days = (end_date - start_date).days + 1
        prev_end_date = start_date - timedelta(days=1)
        prev_start_date = prev_end_date - timedelta(days=span_days - 1)
        prev_start_dt, prev_end_dt = self._to_utc_bounds(prev_start_date, prev_end_date)

        pos_sale_domain = self._get_pos_sale_order_domain(start_dt, end_dt)
        current = self._get_period_metrics(start_dt, end_dt, pos_sale_domain)
        previous = self._get_period_metrics(
            prev_start_dt, prev_end_dt,
            self._get_pos_sale_order_domain(prev_start_dt, prev_end_dt),
        )

        top_products, categories = self._get_product_breakdown(start_dt, end_dt)
        weekday_amounts = None
        if span_days > 1:
            selected_weekdays = {
                (start_date + timedelta(days=offset)).weekday()
                for offset in range(span_days)
            }
            weekday_amounts = dict.fromkeys(selected_weekdays, 0.0)
        daily_sales = self._get_daily_sales_evolution(
            start_dt, end_dt, start_date, end_date, weekday_amounts,
        )
        
        summary_data = {
            'is_empty': not current['transactions'] and not current['sales'],
            'kpis': {
                'sales': {'value': rnd(current['sales']), 'previous': rnd(previous['sales']), 'delta': self._delta(current['sales'], previous['sales'])},
                'transactions': {'value': current['transactions'], 'previous': previous['transactions'], 'delta': self._delta(current['transactions'], previous['transactions'])},
                'avg_ticket': {'value': rnd(self._avg_ticket(current)), 'previous': rnd(self._avg_ticket(previous)), 'delta': self._delta(self._avg_ticket(current), self._avg_ticket(previous))},
                'gross_margin': {'value': rnd(current['margin']), 'previous': rnd(previous['margin']), 'percent': round(self._margin_percent(current), 2), 'delta': self._delta(current['margin'], previous['margin']), 'excluded_sales': rnd(current['uncosted_sales'])},
            },
            'top_products': [
                {'id': pid, 'name': name, 'amount': rnd(amount), 'qty': qty}
                for pid, name, amount, qty in top_products
            ],
            'categories': [{'id': cid, 'name': name, 'amount': rnd(amount)} for cid, name, amount in categories],
            'daily_sales': daily_sales,
            'daily_sales_period': 'month' if (end_date - start_date).days + 1 > 62 else 'day',
            'reorder_alerts': self._get_reorder_alerts(),
            'latest_sales': self._get_latest_sales(),
            'access': {
                'reorder': self.env['stock.warehouse.orderpoint'].has_access('read'),
                'create_po': self.env['purchase.order'].has_access('create'),
            }
        }

        sales_data = {
            'payments': self._get_payment_methods(start_dt, end_dt),
            'cashiers': self._get_sales_by_cashier(start_dt, end_dt),
            'hours': self._get_sales_by_hour(start_dt, end_dt),
            'weekday_sales': [
                {'weekday': weekday, 'amount': rnd(amount)}
                for weekday, amount in sorted((weekday_amounts or {}).items())
            ],
            'traffic': self._get_traffic_by_quarter_hour(
                start_dt, end_dt, pos_sale_domain,
            ),
            'uom_sales': self._get_uom_breakdown(start_dt, end_dt),
            'top_customers': self._get_top_customers(start_dt, end_dt),
        }

        self._add_intraday_reference(sales_data, start_date, end_date)

        bottom_products, bottom_products_by_qty = self._get_bottom_products(start_dt, end_dt)
        products_data = {
            'bottom_products': bottom_products,
            'bottom_products_by_qty': bottom_products_by_qty,
            'category_margins': self._get_margin_by_category(start_dt, end_dt),
            'dead_stock': self._get_dead_stock(),
        }

        inventory_data = {
            'inventory_value': rnd(self._get_inventory_value()),
            'purchases_in_transit': rnd(self._get_purchases_in_transit()),
            'receivables': rnd(self._get_receivables()),
            'vendor_purchases': self._get_purchases_by_vendor(start_dt, end_dt),
        }

        return {
            'currency_id': currency.id,
            'period': {'date_from': fields.Date.to_string(start_date), 'date_to': fields.Date.to_string(end_date)},
            'summary_data': summary_data,
            'sales_data': sales_data,
            'products_data': products_data,
            'inventory_data': inventory_data,
        }

    @api.model
    def _can_read(self, model_name):
        return model_name in self.env and self.env[model_name].has_access('read')

    @api.model
    def _parse_period(self, date_from, date_to):
        try:
            start = fields.Date.to_date(date_from)
            end = fields.Date.to_date(date_to)
        except (ValueError, TypeError) as exc:
            raise ValidationError(_("Invalid date format. Use YYYY-MM-DD.")) from exc
        if not start or not end or start > end:
            raise ValidationError(_("Invalid date range."))
        if start.year + MAX_PERIOD_YEARS > 9999:
            raise ValidationError(_("Invalid date range."))
        try:
            anniversary = start.replace(year=start.year + MAX_PERIOD_YEARS)
        except ValueError:
            anniversary = start.replace(year=start.year + MAX_PERIOD_YEARS, day=28)
        max_end = anniversary - timedelta(days=1)
        if end > max_end:
            raise ValidationError(_("The date range cannot exceed one year."))
        return start, end

    @api.model
    def _to_utc_bounds(self, start_date, end_date):
        try:
            tz = pytz.timezone(self.env.user.tz or 'UTC')
        except pytz.UnknownTimeZoneError:
            tz = pytz.UTC
        def to_utc(day):
            local = tz.localize(datetime.combine(day, time.min))
            return local.astimezone(pytz.UTC).replace(tzinfo=None)
        return to_utc(start_date), to_utc(end_date + timedelta(days=1))

    @staticmethod
    def _avg_ticket(metrics):
        return metrics['sales'] / metrics['transactions'] if metrics['transactions'] else 0.0

    @staticmethod
    def _margin_percent(metrics):
        base = metrics['margin_base']
        return metrics['margin'] / base * 100.0 if base else 0.0

    @staticmethod
    def _delta(current, previous):
        if not previous: return None
        return round((current - previous) / abs(previous) * 100.0, 2)

    def _order_domain(self, states, start_dt, end_dt=None):
        domain = self._currency_domain() + [('state', 'in', states), ('date_order', '>=', start_dt)]
        if end_dt: domain.append(('date_order', '<', end_dt))
        return domain

    def _line_domain(self, states, start_dt, end_dt=None):
        domain = self._currency_domain('order_id.currency_id') + [('order_id.state', 'in', states), ('order_id.date_order', '>=', start_dt)]
        if end_dt: domain.append(('order_id.date_order', '<', end_dt))
        return domain

    @api.model
    def _get_period_metrics(self, start_dt, end_dt, pos_sale_domain):
        sales = margin = margin_base = uncosted_sales = 0.0
        transactions = 0
        if self._can_read('pos.order'):
            order_domain = self._order_domain(POS_VALID_STATES, start_dt, end_dt)
            pos_orders = self.env['pos.order']
            [(total, tax)] = pos_orders._read_group(
                order_domain,
                aggregates=['amount_total:sum', 'amount_tax:sum'],
            )
            sales += (total or 0.0) - (tax or 0.0)
            refund_ids = self._get_pos_refund_order_ids(start_dt, end_dt)
            if refund_ids:
                refunds = pos_orders.search_read(
                    order_domain + [('id', 'in', list(refund_ids)), ('amount_total', '>', 0)],
                    ['amount_total', 'amount_tax'],
                )
                sales -= sum(
                    2 * ((order['amount_total'] or 0.0) - (order['amount_tax'] or 0.0))
                    for order in refunds
                )
            transactions += pos_orders.search_count(pos_sale_domain)
            pos_margin, pos_costed, pos_uncosted = self._get_pos_margin(start_dt, end_dt)
            margin += pos_margin; margin_base += pos_costed; uncosted_sales += pos_uncosted
        if self._can_read('sale.order'):
            [(untaxed, count)] = self.env['sale.order']._read_group(self._order_domain(SALE_VALID_STATES, start_dt, end_dt), aggregates=['amount_untaxed:sum', '__count'])
            sales += untaxed or 0.0
            transactions += count
            sale_margin, sale_costed, sale_uncosted = self._get_sale_margin(start_dt, end_dt)
            margin += sale_margin; margin_base += sale_costed; uncosted_sales += sale_uncosted
        return {'sales': sales, 'transactions': transactions, 'margin': margin, 'margin_base': margin_base, 'uncosted_sales': uncosted_sales}

    @api.model
    def _get_pos_margin(self, start_dt, end_dt):
        line_model = self.env['pos.order.line']
        domain = self._line_domain(POS_VALID_STATES, start_dt, end_dt)
        if 'refunded_orderline_id' in line_model._fields:
            line_domains = (
                (domain + [('refunded_orderline_id', '=', False)], 1),
                (domain + [('refunded_orderline_id', '!=', False)], -1),
            )
        else:
            line_domains = ((domain, 1),)

        product_totals = defaultdict(lambda: [0.0, 0.0])
        for line_domain, sign in line_domains:
            groups = line_model._read_group(
                line_domain,
                groupby=['company_id', 'product_id'],
                aggregates=['qty:sum', 'price_subtotal:sum'],
            )
            for company, product, qty, subtotal in groups:
                if product:
                    product_totals[(company, product)][0] += (
                        sign * abs(qty or 0.0) if sign < 0 else qty or 0.0
                    )
                    product_totals[(company, product)][1] += (
                        sign * abs(subtotal or 0.0) if sign < 0 else subtotal or 0.0
                    )
        if not product_totals:
            return 0.0, 0.0, 0.0
        margin = costed = uncosted = 0.0
        for (company, product), (qty, subtotal) in product_totals.items():
            if (self.env.context.get('dashboard_currency_id')
                    and company.currency_id.id != self.env.context['dashboard_currency_id']):
                uncosted += subtotal
                continue
            cost = product.with_company(company).standard_price
            if cost > 0:
                margin += subtotal - qty * cost
                costed += subtotal
            else:
                uncosted += subtotal
        return margin, costed, uncosted

    @api.model
    def _get_sale_margin(self, start_dt, end_dt):
        lines = self.env['sale.order.line']
        domain = self._line_domain(SALE_VALID_STATES, start_dt, end_dt)
        [(margin, costed)] = lines._read_group(domain + [('purchase_price', '>', 0)], aggregates=['margin:sum', 'price_subtotal:sum'])
        [(total,)] = lines._read_group(domain, aggregates=['price_subtotal:sum'])
        costed = costed or 0.0
        return margin or 0.0, costed, max((total or 0.0) - costed, 0.0)

    @api.model
    def _get_product_breakdown(self, start_dt, end_dt):
        totals = self._get_product_sales_totals(start_dt, end_dt)
        if not totals:
            return [], []
        products = self.env['product.product'].with_context(active_test=False).browse(list(totals))
        products.fetch(['name', 'categ_id'])
        top = sorted(totals.items(), key=lambda item: item[1]['amount'], reverse=True)
        top_products = [
            (
                pid,
                products.browse(pid).display_name or _('Product'),
                values['amount'],
                values['qty'],
            )
            for pid, values in top[:TOP_PRODUCTS_LIMIT]
            if values['amount'] > 0
        ]
        category_totals = defaultdict(float)
        for product in products:
            if product.categ_id:
                category_totals[product.categ_id] += totals[product.id]['amount']
        ranked = sorted(((c, a) for c, a in category_totals.items() if a > 0), key=lambda i: i[1], reverse=True)
        categories = [(c.id, c.name or _("Uncategorized"), a) for c, a in ranked[:MAX_CATEGORIES]]
        others = sum(a for c, a in ranked[MAX_CATEGORIES:])
        if others > 0: categories.append((0, _("Others"), others))
        return top_products, categories

    @api.model
    def _get_product_sales_totals(self, start_dt, end_dt, product_ids=None):
        totals = defaultdict(lambda: {'amount': 0.0, 'qty': 0.0})
        for model_name, states in (('pos.order.line', POS_VALID_STATES), ('sale.order.line', SALE_VALID_STATES)):
            if not self._can_read(model_name):
                continue
            domain = self._line_domain(states, start_dt, end_dt) + [('product_id', '!=', False)]
            if product_ids is not None:
                domain.append(('product_id', 'in', product_ids))
            line_model = self.env[model_name]
            has_refund_link = (
                model_name == 'pos.order.line'
                and 'refunded_orderline_id' in line_model._fields
            )
            line_domains = (
                (
                    (domain + [('refunded_orderline_id', '=', False)], False),
                    (domain + [('refunded_orderline_id', '!=', False)], True),
                )
                if has_refund_link
                else ((domain, False),)
            )
            for line_domain, is_refund in line_domains:
                groups = line_model._read_group(
                    line_domain,
                    groupby=['product_id'],
                    aggregates=[
                        'price_subtotal:sum',
                        'qty:sum' if model_name == 'pos.order.line' else 'product_uom_qty:sum',
                    ],
                )
                for product, subtotal, qty in groups:
                    if product:
                        if is_refund:
                            totals[product.id]['amount'] -= abs(subtotal or 0.0)
                            totals[product.id]['qty'] -= abs(qty or 0.0)
                        else:
                            totals[product.id]['amount'] += subtotal or 0.0
                            totals[product.id]['qty'] += qty or 0.0
        return totals

    @api.model
    def _get_daily_sales_evolution(
        self, start_dt, end_dt, start_date, end_date, weekday_amounts=None,
    ):
        """Collect daily/monthly sales and optional weekday totals."""
        use_months = (end_date - start_date).days + 1 > 62
        amounts = defaultdict(float)
        if use_months:
            month = start_date.replace(day=1)
            while month <= end_date:
                amounts[month.strftime('%Y-%m')] = 0.0
                month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        else:
            for offset in range((end_date - start_date).days + 1):
                day = start_date + timedelta(days=offset)
                amounts[day.strftime('%Y-%m-%d')] = 0.0

        refund_ids = self._get_pos_refund_order_ids(start_dt, end_dt)
        for model_name, states in (('pos.order', POS_VALID_STATES), ('sale.order', SALE_VALID_STATES)):
            if not self._can_read(model_name): continue
            domain = self._order_domain(states, start_dt, end_dt)
            orders = self.env[model_name].search_read(domain, ['id', 'date_order', 'amount_total'])
            try:
                tz = pytz.timezone(self.env.user.tz or 'UTC')
            except pytz.UnknownTimeZoneError:
                tz = pytz.UTC
            for order in orders:
                if not order['date_order']:
                    continue
                local_dt = pytz.UTC.localize(order['date_order']).astimezone(tz)
                key = local_dt.strftime('%Y-%m' if use_months else '%Y-%m-%d')
                amount = order['amount_total'] or 0.0
                if model_name == 'pos.order' and order['id'] in refund_ids:
                    amount = -abs(amount)
                amounts[key] += amount
                if weekday_amounts is not None:
                    weekday_amounts[local_dt.weekday()] += amount

        return [{'date': date, 'amount': self._round_amount(amount)} for date, amount in sorted(amounts.items())]

    @api.model
    def _get_pos_refund_order_ids(self, start_dt, end_dt):
        line_model = self.env['pos.order.line']
        if (
            not self._can_read('pos.order.line')
            or 'refunded_orderline_id' not in line_model._fields
        ):
            return set()
        refund_lines = line_model.search_read(
            self._line_domain(POS_VALID_STATES, start_dt, end_dt)
            + [('refunded_orderline_id', '!=', False)],
            ['order_id'],
        )
        return {line['order_id'][0] for line in refund_lines if line['order_id']}

    @api.model
    def _get_pos_sale_order_domain(self, start_dt, end_dt):
        """Select POS orders that still count as sales for traffic and KPIs."""
        refund_ids = self._get_pos_refund_order_ids(start_dt, end_dt)
        excluded_ids = refund_ids | self._get_fully_refunded_pos_order_ids(
            start_dt, end_dt,
        )
        return self._order_domain(POS_VALID_STATES, start_dt, end_dt) + [
            ('amount_total', '>=', 0),
            ('id', 'not in', list(excluded_ids)),
        ]

    @api.model
    def _get_fully_refunded_pos_order_ids(self, start_dt, end_dt):
        """Find original POS orders with every positive line fully returned.

        Use the date range for the original order. A later confirmed return
        can also fully refund an order in the selected range.
        """
        if not (
            self._can_read('pos.order') and self._can_read('pos.order.line')
        ):
            return set()

        lines = self.env['pos.order.line']
        if 'refunded_orderline_id' not in lines._fields:
            return set()

        refunds = lines._read_group(
            [
                ('order_id.state', 'in', POS_VALID_STATES),
                ('refunded_orderline_id.qty', '>', 0),
                ('refunded_orderline_id.order_id.state', 'in', POS_VALID_STATES),
                ('refunded_orderline_id.order_id.date_order', '>=', start_dt),
                ('refunded_orderline_id.order_id.date_order', '<', end_dt),
            ] + self._currency_domain('order_id.currency_id'),
            groupby=['refunded_orderline_id'],
            aggregates=['qty:sum'],
        )
        if not refunds:
            return set()

        refunded_qty = {line.id: abs(qty or 0.0) for line, qty in refunds}
        order_ids = lines.browse(list(refunded_qty)).mapped('order_id').ids
        original_lines = lines.search_fetch(
            [('order_id', 'in', order_ids), ('qty', '>', 0)],
            ['order_id', 'product_id', 'qty'],
        )
        fully_refunded_ids = set()
        partially_refunded_ids = set()
        for line in original_lines:
            if line.id in refunded_qty and float_compare(
                refunded_qty[line.id],
                line.qty,
                precision_rounding=line.product_id.uom_id.rounding,
            ) >= 0:
                fully_refunded_ids.add(line.order_id.id)
            else:
                partially_refunded_ids.add(line.order_id.id)

        return fully_refunded_ids - partially_refunded_ids

    @api.model
    def _get_top_customers(self, start_dt, end_dt):
        customers = defaultdict(float)
        for model_name, states, partner_field, amt_field in (
            ('pos.order', POS_VALID_STATES, 'partner_id', 'amount_total'),
            ('sale.order', SALE_VALID_STATES, 'partner_id', 'amount_total')
        ):
            if not self._can_read(model_name): continue
            domain = self._order_domain(states, start_dt, end_dt) + [(partner_field, '!=', False), ('amount_total', '>', 0)]
            groups = self.env[model_name]._read_group(domain, groupby=[partner_field], aggregates=[f'{amt_field}:sum'])
            for partner, amount in groups:
                if partner: customers[partner] += amount or 0.0

        ranked = sorted(((p, a) for p, a in customers.items() if a > 0), key=lambda x: x[1], reverse=True)[:5]
        return [{'name': p.display_name, 'amount': self._round_amount(a)} for p, a in ranked]

    @api.model
    def _get_dead_stock(self):
        since = fields.Datetime.now() - timedelta(days=30)
        sold_ids = self._get_sold_product_ids(since)
        
        quant_groups = self.env['stock.quant']._read_group(
            self._company_domain() + [('location_id.usage', '=', 'internal'), ('quantity', '>', 0)],
            groupby=['product_id']
        )
        stock_pids = set(g[0].id for g in quant_groups if g[0])
        dead_pids = list(stock_pids - sold_ids)
        
        if not dead_pids: return []
        
        products = self.env['product.product'].browse(dead_pids[:10])
        return [{'name': p.display_name, 'qty_available': p.qty_available, 'uom': p.uom_id.name} for p in products]

    @api.model
    def _get_bottom_products(self, start_dt, end_dt):
        quant_groups = self.env['stock.quant']._read_group(
            self._company_domain() + [('location_id.usage', '=', 'internal'), ('quantity', '>', 0)],
            groupby=['product_id']
        )
        product_ids_with_stock = [g[0].id for g in quant_groups if g[0]]
        if not product_ids_with_stock:
            return [], []

        totals = self._get_product_sales_totals(start_dt, end_dt, product_ids_with_stock)
        for pid in product_ids_with_stock:
            totals.setdefault(pid, {'amount': 0.0, 'qty': 0.0})

        bottom_by_amount = sorted(
            totals.items(),
            key=lambda item: item[1]['amount'],
        )[:TOP_PRODUCTS_LIMIT]
        bottom_by_qty = sorted(
            totals.items(),
            key=lambda item: item[1]['qty'],
        )[:TOP_PRODUCTS_LIMIT]
        products = self.env['product.product'].browse(product_ids_with_stock)
        products.fetch(['display_name'])

        def serialize(ranked):
            return [
                {
                    'id': pid,
                    'name': products.browse(pid).display_name or _('Product'),
                    'amount': values['amount'],
                    'qty': values['qty'],
                }
                for pid, values in ranked
            ]

        return serialize(bottom_by_amount), serialize(bottom_by_qty)

    @api.model
    def _get_margin_by_category(self, start_dt, end_dt):
        categs = defaultdict(lambda: {'sales': 0.0, 'cost': 0.0})
        if self._can_read('pos.order.line'):
            groups = self.env['pos.order.line']._read_group(
                self._line_domain(POS_VALID_STATES, start_dt, end_dt) + [('product_id', '!=', False)],
                groupby=['company_id', 'product_id'], aggregates=['qty:sum', 'price_subtotal:sum'])
            for company, prod, qty, subtotal in groups:
                if prod:
                    if (self.env.context.get('dashboard_currency_id')
                            and company.currency_id.id != self.env.context['dashboard_currency_id']):
                        continue
                    c_name = prod.categ_id.name if prod.categ_id else _("Uncategorized")
                    categs[c_name]['sales'] += subtotal or 0.0
                    categs[c_name]['cost'] += (qty or 0.0) * prod.with_company(company).standard_price
        if self._can_read('sale.order.line'):
            lines = self.env['sale.order.line'].search(self._line_domain(SALE_VALID_STATES, start_dt, end_dt))
            for line in lines:
                if line.product_id:
                    c_name = line.product_id.categ_id.name if line.product_id.categ_id else _("Uncategorized")
                    categs[c_name]['sales'] += line.price_subtotal or 0.0
                    categs[c_name]['cost'] += (line.product_uom_qty or 0.0) * line.purchase_price
        res = []
        for name, data in categs.items():
            margin = data['sales'] - data['cost']
            margin_pct = (margin / data['sales'] * 100) if data['sales'] > 0 else 0.0
            res.append({'name': name, 'sales': data['sales'], 'margin_pct': margin_pct})
        return sorted(res, key=lambda x: x['sales'], reverse=True)[:6]

    @api.model
    def _get_inventory_value(self):
        quant = self.env['stock.quant']
        if not quant.has_access('read'): return 0.0
        groups = quant._read_group(self._currency_domain('company_id.currency_id') + [
            ('location_id.usage', '=', 'internal'), ('company_id', 'in', self.env.companies.ids),
            ('quantity', '>', 0)], groupby=['company_id', 'product_id'], aggregates=['quantity:sum'])
        if not groups: return 0.0
        return sum(qty * product.with_company(company).standard_price
                   for company, product, qty in groups if company and product and qty)

    @api.model
    def _get_purchases_in_transit(self):
        purchase = self.env['purchase.order']
        if not purchase.has_access('read'): return 0.0
        [(amount,)] = purchase._read_group(self._currency_domain() + [('state', 'in', ('purchase', 'done')), ('receipt_status', 'in', ('pending', 'partial'))], aggregates=['amount_untaxed:sum'])
        return amount or 0.0

    @api.model
    def _get_purchases_by_vendor(self, start_dt, end_dt):
        purchase = self.env['purchase.order']
        if not purchase.has_access('read'): return []
        groups = purchase._read_group(
            self._currency_domain() + [('state', 'in', ('purchase', 'done')), ('date_order', '>=', start_dt), ('date_order', '<', end_dt)],
            groupby=['partner_id'], aggregates=['amount_untaxed:sum'])
        return [{'name': p.display_name or _('Vendor'), 'amount': amt} for p, amt in groups if p and amt > 0]

    @api.model
    def _get_sold_product_ids(self, since):
        # Replenishment and dead stock describe physical stock across currencies.
        stock_dashboard = self.with_context(dashboard_currency_id=False)
        sold_ids = set()
        for model_name, states in (('pos.order.line', POS_VALID_STATES), ('sale.order.line', SALE_VALID_STATES)):
            if not self._can_read(model_name): continue
            domain = stock_dashboard._line_domain(states, since)
            groups = self.env[model_name]._read_group(domain, groupby=['product_id'])
            sold_ids.update(g[0].id for g in groups if g[0])
        return sold_ids

    @api.model
    def _get_reorder_alerts(self, limit=REORDER_ALERTS_LIMIT):
        orderpoint = self.env['stock.warehouse.orderpoint']
        if not orderpoint.has_access('read'): return []
        since = fields.Datetime.now() - timedelta(days=REORDER_LOOKBACK_DAYS)
        sold_ids = self._get_sold_product_ids(since)
        if not sold_ids: return []
        orderpoints = orderpoint.search_fetch(self._company_domain() + [('product_id', 'in', list(sold_ids))], ['product_id', 'product_min_qty', 'product_max_qty'])
        below = orderpoints.filtered(lambda op: float_compare(op.qty_forecast, op.product_min_qty, precision_digits=3) < 0)
        below = below.sorted(lambda op: op.product_min_qty - op.qty_forecast, reverse=True)[:limit]
        return [{'orderpoint_id': op.id, 'product_id': op.product_id.id, 'name': op.product_id.display_name, 'qty_on_hand': round(op.qty_on_hand, 2), 'qty_forecast': round(op.qty_forecast, 2), 'min_qty': round(op.product_min_qty, 2)} for op in below]

    @api.model
    def _get_receivables(self):
        move = self.env['account.move']
        if not move.has_access('read'): return 0.0
        groups = move._read_group(self._currency_domain() + [
            ('move_type', 'in', ('out_invoice', 'out_refund')), ('state', '=', 'posted'),
            ('payment_state', 'in', ('not_paid', 'partial'))],
            groupby=['move_type'], aggregates=['amount_residual:sum'])
        return sum((amount or 0.0) * (-1 if kind == 'out_refund' else 1)
                   for kind, amount in groups)

    @api.model
    def _get_latest_sales(self, limit=LATEST_SALES_LIMIT):
        entries = []
        for kind, model_name, states in (('pos', 'pos.order', POS_VALID_STATES), ('sale', 'sale.order', SALE_VALID_STATES)):
            if not self._can_read(model_name): continue
            orders = self.env[model_name].search_fetch(self._currency_domain() + [('state', 'in', states)], ['name', 'date_order', 'amount_total', 'partner_id'], order='date_order desc, id desc', limit=limit)
            entries.extend({'kind': kind, 'res_model': model_name, 'id': o.id, 'name': o.name or '', 'date': fields.Datetime.to_string(o.date_order) if o.date_order else '', 'amount': o.amount_total, 'partner': o.partner_id.display_name or ''} for o in orders)
        entries.sort(key=lambda e: e['date'], reverse=True)
        return entries[:limit]

    @api.model
    def _get_payment_methods(self, start_dt, end_dt):
        if not self._can_read('pos.payment'): return []
        groups = self.env['pos.payment']._read_group(
            self._currency_domain('pos_order_id.currency_id') + [('pos_order_id.state', 'in', POS_VALID_STATES), ('pos_order_id.date_order', '>=', start_dt), ('pos_order_id.date_order', '<', end_dt)],
            groupby=['payment_method_id'], aggregates=['amount:sum'])
        return [{'name': pm.name, 'amount': amt} for pm, amt in groups if pm and amt > 0]

    @api.model
    def _get_sales_by_cashier(self, start_dt, end_dt):
        if not self._can_read('pos.order'): return []
        groups = self.env['pos.order']._read_group(
            self._order_domain(POS_VALID_STATES, start_dt, end_dt),
            groupby=['user_id'], aggregates=['amount_total:sum'])
        return [{'name': u.name or _('Cashier'), 'amount': amt} for u, amt in groups if amt > 0]

    @api.model
    def _add_intraday_reference(self, sales_data, start_date, end_date):
        """Compare with twelve preceding weeks, matched by local weekday.

        Read order timestamps once per source and POS quantities in bulk.
        Keep the same source and refund rules as the selected-period charts.
        """
        today = fields.Date.context_today(self)
        history_end = min(start_date, today)
        history_start = history_end - timedelta(
            days=min(84, history_end.toordinal() - 1),
        )
        if history_start >= history_end:
            return
        start_dt, end_dt = self._to_utc_bounds(
            history_start, history_end - timedelta(days=1),
        )
        timezone = pytz.timezone(self.env.user.tz or 'UTC')
        hourly = defaultdict(lambda: defaultdict(float))
        traffic = defaultdict(lambda: defaultdict(float))
        weekdays = defaultdict(lambda: defaultdict(float))
        refund_ids = (
            self._get_pos_refund_order_ids(start_dt, end_dt)
            if sales_data.get('weekday_sales') else set()
        )
        first_dates = {}
        for model_name, states in (
            ('pos.order', POS_VALID_STATES),
            ('sale.order', SALE_VALID_STATES),
        ):
            if not self._can_read(model_name):
                continue
            model = self.env[model_name]
            first = model.search_fetch(self._currency_domain() + [
                ('state', 'in', states), ('date_order', '<', end_dt),
                ('amount_total', '>', 0),
            ], ['date_order'], order='date_order, id', limit=1)
            if first:
                first_dates[model_name] = pytz.UTC.localize(
                    first.date_order,
                ).astimezone(timezone).date()
            orders = model.search_fetch(
                self._order_domain(states, start_dt, end_dt),
                ['date_order', 'amount_total'],
            )
            eligible_ids = set()
            if model_name == 'pos.order':
                eligible_ids = set(model.search(
                    self._get_pos_sale_order_domain(start_dt, end_dt)
                    + [('amount_total', '>', 0)],
                ).ids)
            order_slots = {}
            for order in orders:
                if not order.date_order:
                    continue
                local = pytz.UTC.localize(
                    order.date_order,
                ).astimezone(timezone)
                weekday = local.weekday()
                minute = local.hour * 60 + local.minute
                hour_slot = (weekday, local.hour * 60)
                if sales_data.get('weekday_sales'):
                    amount = order.amount_total
                    if model_name == 'pos.order' and order.id in refund_ids:
                        amount = -abs(amount)
                    weekdays[(weekday, weekday)]['amount'] += amount
                if model_name == 'pos.order':
                    hourly[hour_slot]['amount'] += order.amount_total
                    order_slots[order.id] = hour_slot
                is_sale = (
                    order.id in eligible_ids if model_name == 'pos.order'
                    else order.amount_total > 0
                )
                if is_sale:
                    traffic[(weekday, minute // 15 * 15)]['count'] += 1
            if (
                model_name == 'pos.order'
                and orders and self._can_read('pos.order.line')
            ):
                groups = self.env['pos.order.line']._read_group(
                    [('order_id', 'in', orders.ids)],
                    groupby=['order_id'], aggregates=['qty:sum'],
                )
                for order, qty in groups:
                    if order.id in order_slots:
                        hourly[order_slots[order.id]]['qty'] += qty or 0.0

        hour_reference = _weekday_reference(
            hourly, history_start, history_end,
            first_dates.get('pos.order'), start_date, end_date,
        )
        traffic_reference = _weekday_reference(
            traffic, history_start, history_end,
            min(first_dates.values()) if first_dates else None,
            start_date, end_date,
        )
        if sales_data.get('weekday_sales'):
            weekday_reference = _weekday_reference(
                weekdays, history_start, history_end,
                min(first_dates.values()) if first_dates else None,
                start_date, end_date,
            )
            if weekday_reference is not None:
                for row in sales_data['weekday_sales']:
                    expected = weekday_reference.get(row['weekday'], {})
                    row['average_amount'] = self._round_amount(expected.get('amount', 0.0))
        for name, label, step, metrics, reference in (
            ('hours', 'hour', 60, ('amount', 'qty'), hour_reference),
            ('traffic', 'time', 15, ('count',), traffic_reference),
        ):
            if reference is None:
                continue
            actual = {}
            for row in sales_data[name]:
                hour, minute = map(int, row[label].split(':'))
                actual[hour * 60 + minute] = row
            slots = set(actual) | set(reference)
            if not slots:
                continue
            rows = []
            for slot in range(min(slots), max(slots) + 1, step):
                row = {
                    label: f'{slot // 60:02d}:{slot % 60:02d}',
                }
                for metric in metrics:
                    row[metric] = actual.get(slot, {}).get(metric, 0)
                    value = reference.get(slot, {}).get(metric, 0.0)
                    row['average_' + metric] = self._round_amount(value) if metric == 'amount' else round(value, 2)
                rows.append(row)
            sales_data[name] = rows

    @api.model
    def _get_sales_by_hour(self, start_dt, end_dt):
        if not self._can_read('pos.order'): return []
        orders = self.env['pos.order'].search_fetch(
            self._order_domain(POS_VALID_STATES, start_dt, end_dt),
            ['id', 'date_order', 'amount_total'])
        
        tz = pytz.timezone(self.env.user.tz or 'UTC')
        hours = defaultdict(lambda: {'amount': 0.0, 'qty': 0.0})
        
        order_hours = {}
        for o in orders:
            if o.date_order:
                local_dt = pytz.UTC.localize(o.date_order).astimezone(tz)
                hour_str = f"{local_dt.hour:02d}:00"
                hours[hour_str]['amount'] += o.amount_total
                order_hours[o.id] = hour_str

        if orders:
            lines = self.env['pos.order.line'].search_fetch(
                [('order_id', 'in', orders.ids)],
                ['order_id', 'qty'])
            for line in lines:
                if line.order_id.id in order_hours:
                    hours[order_hours[line.order_id.id]]['qty'] += line.qty

        return [{'hour': h, 'amount': self._round_amount(d['amount']), 'qty': round(d['qty'], 2)} for h, d in sorted(hours.items())]

    @api.model
    def _get_traffic_by_quarter_hour(self, start_dt, end_dt, pos_sale_domain):
        """Count orders in local 15-minute slots, including interior gaps."""
        orders = []
        if self._can_read('pos.order'):
            orders.extend(self.env['pos.order'].search_fetch(
                pos_sale_domain + [('amount_total', '>', 0)],
                ['date_order'],
            ))
        if self._can_read('sale.order'):
            orders.extend(self.env['sale.order'].search_fetch(
                self._order_domain(SALE_VALID_STATES, start_dt, end_dt) + [('amount_total', '>', 0)],
                ['date_order']
            ))

        tz = pytz.timezone(self.env.user.tz or 'UTC')
        traffic = defaultdict(int)

        for order in orders:
            if not order.date_order:
                continue
            local_dt = pytz.UTC.localize(order.date_order).astimezone(tz)
            minute_of_day = local_dt.hour * 60 + local_dt.minute
            slot = (minute_of_day // 15) * 15
            traffic[slot] += 1

        if not traffic:
            return []

        return [
            {
                'time': f'{slot // 60:02d}:{slot % 60:02d}',
                'count': traffic.get(slot, 0),
            }
            for slot in range(min(traffic), max(traffic) + 1, 15)
        ]

    @api.model
    def _get_uom_breakdown(self, start_dt, end_dt):
        kilos = units = 0.0
        for model_name, states, qty_field in (
            ('pos.order.line', POS_VALID_STATES, 'qty'),
            ('sale.order.line', SALE_VALID_STATES, 'product_uom_qty')
        ):
            if not self._can_read(model_name): continue
            domain = self._line_domain(states, start_dt, end_dt) + [('product_id', '!=', False)]
            groups = self.env[model_name]._read_group(domain, groupby=['product_id'], aggregates=[f'{qty_field}:sum'])
            for product, qty in groups:
                if not product or not product.uom_id or not qty: continue
                uom_name = product.uom_id.name.lower()
                if any(x in uom_name for x in ['kg', 'kilo', 'gramo', 'g.', 'lb', 'libra']):
                    kilos += qty
                else:
                    units += qty
        return {'kilos': round(kilos, 2), 'units': round(units, 2)}
