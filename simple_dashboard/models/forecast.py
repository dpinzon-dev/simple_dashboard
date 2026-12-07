import math
from collections import defaultdict
from datetime import datetime, time, timedelta
from statistics import median, pstdev

from markupsafe import Markup
import pytz

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import float_round

from .product import POS_VALID_STATES, SALE_VALID_STATES


def plan_replenishment(stock, rate, daily_in, daily_out, lead, review,
                       safety, minimum, multiple, rounding):
    """Project daily stock and size one receipt arriving after the lead time.

    Scheduled deliveries replace the statistical demand up to their quantity.
    The excess above that demand is added to avoid counting it twice.
    """
    balance = stock
    rows = []
    first_shortage = None
    required = 0.0
    for day in range(lead + review):
        incoming = daily_in.get(day, 0.0)
        demand = max(rate, daily_out.get(day, 0.0))
        balance += incoming - demand
        rows.append((day, incoming, demand, balance))
        if balance < 0 and first_shortage is None:
            first_shortage = day
        if day >= lead:
            required = max(required, safety - balance)
    quantity = max(required, minimum) if required > 0 else 0.0
    if quantity and multiple:
        quantity = math.ceil(round(quantity / multiple, 10)) * multiple
    quantity = float_round(
        quantity, precision_rounding=rounding, rounding_method='UP',
    )
    return quantity, first_shortage, rows


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    dashboard_review_days = fields.Integer(
        string='Días entre compras', default=30,
    )
    dashboard_lead_days = fields.Integer(
        string='Plazo de entrega alternativo (días)', default=7,
        help='Se usa cuando el producto no tiene un proveedor vigente.',
    )
    dashboard_service_level = fields.Selection(
        [('0', 'Sin reserva estadística'), ('1.28', '90%'),
         ('1.65', '95%'), ('2.33', '99%')],
        string='Nivel de servicio', default='1.65', required=True,
        help='Reserva estadística aproximada basada en variación diaria. '
             'No garantiza ausencia de faltantes.',
    )
    dashboard_safety_min = fields.Float(string='Reserva mínima (unidades)')
    dashboard_purchase_min = fields.Float(string='Compra mínima (unidades)')
    dashboard_purchase_multiple = fields.Float(
        string='Múltiplo de compra (unidades)',
        help='Cero utiliza el redondeo de la unidad de inventario.',
    )
    dashboard_demand_factor = fields.Float(
        string='Factor de demanda futura', default=1.0,
        help='1 conserva la demanda y 1,5 estima un aumento del 50%.',
    )
    dashboard_shelf_life_days = fields.Integer(
        string='Vida útil desde recepción (días)',
        help='Cero no limita la cobertura por caducidad.',
    )
    dashboard_excluded_pos_ids = fields.Many2many(
        'pos.order', 'dashboard_excluded_pos_rel', 'template_id', 'order_id',
        string='Órdenes POS excepcionales',
        help='Excluir del pronóstico junto con sus devoluciones vinculadas.',
    )
    dashboard_excluded_sale_ids = fields.Many2many(
        'sale.order', 'dashboard_excluded_sale_rel', 'template_id', 'order_id',
        string='Ventas excepcionales',
    )
    dashboard_purchase_qty = fields.Float(
        string='Compra recomendada',
        compute='_compute_dashboard_plan_template',
    )
    dashboard_plan_html = fields.Html(
        string='Detalle de predicción',
        compute='_compute_dashboard_plan_template',
    )

    @api.constrains(
        'dashboard_review_days', 'dashboard_lead_days',
        'dashboard_safety_min', 'dashboard_purchase_min',
        'dashboard_purchase_multiple', 'dashboard_demand_factor',
        'dashboard_shelf_life_days',
    )
    def _check_dashboard_plan_settings(self):
        for product in self:
            if not 1 <= product.dashboard_review_days <= 180:
                raise ValidationError(
                    _("El intervalo entre compras debe ser de 1 a 180 días.")
                )
            if not 0 <= product.dashboard_lead_days <= 180:
                raise ValidationError(
                    _("El plazo alternativo debe estar entre 0 y 180 días.")
                )
            values = (
                product.dashboard_safety_min, product.dashboard_purchase_min,
                product.dashboard_purchase_multiple,
                product.dashboard_demand_factor,
                product.dashboard_shelf_life_days,
            )
            if any(not math.isfinite(value) or value < 0 for value in values):
                raise ValidationError(
                    _("Los parámetros deben ser finitos y no negativos.")
                )

    @api.depends(
        'product_variant_ids.dashboard_purchase_qty',
        'product_variant_ids.dashboard_plan_html',
    )
    @api.depends_context(
        'uid', 'allowed_company_ids', 'warehouse_id', 'location',
    )
    def _compute_dashboard_plan_template(self):
        for template in self:
            variants = template.product_variant_ids
            template.dashboard_purchase_qty = sum(
                variants.mapped('dashboard_purchase_qty')
            )
            template.dashboard_plan_html = Markup('').join(
                Markup('<h4>%s</h4>%s') % (
                    variant.display_name,
                    Markup(variant.dashboard_plan_html or ''),
                )
                for variant in variants
            )


class ProductProduct(models.Model):
    _inherit = 'product.product'

    dashboard_purchase_qty = fields.Float(
        string='Compra recomendada', compute='_compute_dashboard_plan',
    )
    dashboard_plan_html = fields.Html(
        string='Detalle de predicción', compute='_compute_dashboard_plan',
    )

    def _dashboard_daily_demand(self, start_dt, end_dt):
        """Read daily net demand in inventory units and local dates."""
        daily = defaultdict(lambda: defaultdict(float))
        for model_name, states, quantity in (
            ('pos.order.line', POS_VALID_STATES, 'qty'),
            ('sale.order.line', SALE_VALID_STATES, 'product_uom_qty'),
        ):
            lines = self.env[model_name]
            if not lines.has_access('read'):
                continue
            groupby = ['product_id', 'order_id']
            if model_name == 'sale.order.line':
                groupby.append('product_uom_id')
            domain = [
                ('product_id', 'in', self.ids),
                ('order_id.state', 'in', states),
                ('order_id.date_order', '>=', start_dt),
                ('order_id.date_order', '<', end_dt),
            ]
            groups = lines._read_group(
                domain, groupby=groupby, aggregates=[quantity + ':sum'],
            )
            orders = self.env[
                'pos.order' if model_name == 'pos.order.line' else 'sale.order'
            ].browse([group[1].id for group in groups if group[1]])
            orders.fetch(['date_order'])
            dates = {
                order.id: fields.Datetime.context_timestamp(
                    self, order.date_order,
                ).date() for order in orders if order.date_order
            }
            for group in groups:
                product, order = group[:2]
                if not product or order.id not in dates:
                    continue
                excluded = (
                    product.dashboard_excluded_pos_ids
                    if model_name == 'pos.order.line'
                    else product.dashboard_excluded_sale_ids
                )
                if order in excluded:
                    continue
                qty = group[-1] or 0.0
                if model_name == 'sale.order.line':
                    qty = group[2]._compute_quantity(
                        qty, product.uom_id, round=False,
                    )
                daily[product.id][dates[order.id]] += qty

        # Excluded POS sales must also exclude the corresponding return lines.
        lines = self.env['pos.order.line']
        if lines.has_access('read'):
            excluded_ids = self.mapped('dashboard_excluded_pos_ids').ids
            if excluded_ids:
                refunds = lines.search_fetch([
                    ('product_id', 'in', self.ids),
                    ('refunded_orderline_id.order_id', 'in', excluded_ids),
                    ('order_id.state', 'in', POS_VALID_STATES),
                    ('order_id.date_order', '>=', start_dt),
                    ('order_id.date_order', '<', end_dt),
                ], ['product_id', 'qty', 'order_id', 'refunded_orderline_id'])
                for line in refunds:
                    product = line.product_id
                    if (
                        line.order_id in product.dashboard_excluded_pos_ids
                        or line.refunded_orderline_id.order_id
                        not in product.dashboard_excluded_pos_ids
                    ):
                        continue
                    day = fields.Datetime.context_timestamp(
                        self, line.order_id.date_order,
                    ).date()
                    daily[product.id][day] -= line.qty
        return daily

    def _dashboard_stock_flows(self, start_dt, end_dt):
        """Aggregate historical and scheduled movements in the stock scope."""
        flows = {
            name: defaultdict(lambda: defaultdict(float))
            for name in ('done_in', 'done_out', 'in', 'out')
        }
        moves = self.env['stock.move']
        if not moves.has_access('read'):
            return flows
        _, incoming, outgoing = self._get_domain_locations()
        for name, location_domain in (('in', incoming), ('out', outgoing)):
            for done in (True, False):
                domain = list(location_domain) + [
                    ('product_id', 'in', self.ids),
                    ('state', 'in', ('done',) if done else (
                        'waiting', 'confirmed', 'assigned',
                        'partially_available',
                    )),
                    ('date', '<', end_dt),
                ]
                if done:
                    domain.append(('date', '>=', start_dt))
                records = moves.search_fetch(
                    domain, ['product_id', 'date', 'product_qty'],
                )
                key = 'done_' + name if done else name
                for move in records:
                    day = fields.Datetime.context_timestamp(
                        self, move.date,
                    ).date()
                    flows[key][move.product_id.id][day] += move.product_qty
        return flows

    @api.depends(
        'qty_available', 'dashboard_seasonal_daily_sales',
        'dashboard_review_days', 'dashboard_lead_days',
        'dashboard_service_level', 'dashboard_safety_min',
        'dashboard_purchase_min', 'dashboard_purchase_multiple',
        'dashboard_demand_factor', 'dashboard_shelf_life_days',
        'dashboard_excluded_pos_ids', 'dashboard_excluded_sale_ids',
        'seller_ids.delay', 'seller_ids.min_qty',
    )
    @api.depends_context(
        'uid', 'allowed_company_ids', 'warehouse_id', 'location', 'tz',
    )
    def _compute_dashboard_plan(self):
        if not self:
            return
        today = fields.Date.context_today(self)
        now = fields.Datetime.now()
        tz = self.env.tz
        start_day = today - timedelta(days=30)
        start_dt = tz.localize(
            datetime.combine(start_day, time.min),
        ).astimezone(pytz.UTC).replace(tzinfo=None)
        end_dt = now + timedelta(days=361)
        daily = self._dashboard_daily_demand(start_dt, now)
        flows = self._dashboard_stock_flows(start_dt, end_dt)
        flows['leads'] = self._dashboard_observed_leads(today)
        for product in self:
            product._dashboard_set_plan(today, daily[product.id], flows)

    def _dashboard_observed_leads(self, today):
        """Read full-receipt lead times for the product batch in one query."""
        if not all(
            self.env[name].has_access('read')
            for name in ('purchase.order', 'purchase.order.line', 'stock.move')
        ):
            return {}
        lines = self.env['purchase.order.line'].search_fetch([
            ('product_id', 'in', self.ids),
            ('order_id.company_id', '=', self.env.company.id),
            ('order_id.state', 'in', ('purchase', 'done')),
            ('order_id.date_approve', '>=', today - timedelta(days=180)),
        ], ['product_id', 'order_id', 'move_ids',
            'qty_received', 'product_qty'])
        receipts = defaultdict(list)
        incomplete = set()
        approvals = {}
        for line in lines:
            order = line.order_id
            if not order.date_approve:
                continue
            key = (line.product_id.id, order.partner_id.id, order.id)
            if line.qty_received < line.product_qty:
                incomplete.add(key)
                continue
            approvals[key] = order.date_approve
            for move in line.move_ids:
                if (
                    move.state == 'done'
                    and move.location_dest_id.usage == 'internal'
                    and move.location_id.usage == 'supplier'
                ):
                    receipts[key].append(move.date)
        delays = defaultdict(list)
        for key, dates in receipts.items():
            if key in incomplete or not dates:
                continue
            delay = (max(dates) - approvals[key]).total_seconds() / 86400
            if delay >= 0:
                delays[key[:2]].append(delay)
        return {key: median(values) for key, values in delays.items()}

    def _dashboard_set_plan(self, today, sales, flows):
        """Estimate lost sales, safety stock, lead time and daily risk."""
        self.ensure_one()
        pid = self.id
        done_in, done_out = flows['done_in'][pid], flows['done_out'][pid]
        balance = self.qty_available
        samples = []
        stockout_days = 0
        for offset in range(31):
            day = today - timedelta(days=offset)
            closing = balance
            balance -= done_in.get(day, 0.0) - done_out.get(day, 0.0)
            created_day = fields.Datetime.context_timestamp(
                self, self.create_date,
            ).date() if self.create_date else today - timedelta(days=30)
            if offset == 0 or day < created_day:
                continue
            qty = max(0.0, sales.get(day, 0.0))
            if (
                self.env['stock.move'].has_access('read')
                and closing <= 0 and balance <= 0 and not qty
            ):
                stockout_days += 1
            else:
                samples.append(qty)
        recent = sum(samples) / len(samples) if samples else 0.0
        # Keep the established seasonal blend unless exclusions need a clean
        # recent baseline; stockout correction scales the observed demand.
        rate = self.dashboard_seasonal_daily_sales
        if self.dashboard_excluded_pos_ids or self.dashboard_excluded_sale_ids:
            rate = recent
        elif samples and stockout_days:
            rate *= 30 / len(samples)
        rate = max(0.0, rate) * self.dashboard_demand_factor

        sellers = self.env['product.supplierinfo']
        if sellers.has_access('read'):
            sellers = self._get_filtered_sellers(
                quantity=None, date=today, uom_id=self.uom_id,
            )
        seller = sellers.sorted(
            lambda candidate: (
                candidate.sequence,
                candidate.product_uom_id._compute_quantity(
                    candidate.min_qty, self.uom_id, round=False,
                ),
                candidate.id,
            )
        )[:1]
        lead = (
            max(0, math.ceil(seller.delay))
            if seller else self.dashboard_lead_days
        )
        observed_lead = (
            flows['leads'].get((pid, seller.partner_id.id)) if seller else None
        )
        if observed_lead is not None:
            lead = max(lead, math.ceil(observed_lead))
        lead = min(lead, 180)
        review = self.dashboard_review_days
        if self.dashboard_shelf_life_days:
            review = min(review, self.dashboard_shelf_life_days)
        safety = max(
            self.dashboard_safety_min,
            float(self.dashboard_service_level) * (
                pstdev(samples) if len(samples) > 1 else 0.0
            ) * self.dashboard_demand_factor * math.sqrt(lead + review),
        )
        incoming = defaultdict(float)
        outgoing = defaultdict(float)
        for key, target in (('in', incoming), ('out', outgoing)):
            for day, qty in flows[key][pid].items():
                target[max(0, (day - today).days)] += qty
        supplier_min = seller.product_uom_id._compute_quantity(
            seller.min_qty, self.uom_id, round=False,
        ) if seller else 0.0
        quantity, shortage, rows = plan_replenishment(
            self.qty_available, rate, incoming, outgoing, lead, review,
            safety, max(supplier_min, self.dashboard_purchase_min),
            self.dashboard_purchase_multiple, self.uom_id.rounding,
        )
        self.dashboard_purchase_qty = quantity
        training = [
            max(0.0, sales.get(today - timedelta(days=offset), 0.0))
            for offset in range(8, 31)
        ]
        validation = [
            max(0.0, sales.get(today - timedelta(days=offset), 0.0))
            for offset in range(1, 8)
        ]
        baseline = sum(training) / len(training)
        mae = sum(abs(actual - baseline) for actual in validation) / 7
        summary = _(
            "Demanda diaria: %(rate)s. Reserva: %(safety)s. "
            "Entrega: %(lead)s días. "
            "Días sin stock estimados (30d): %(empty)s.",
            rate=round(rate, 2), safety=round(safety, 2),
            lead=lead, empty=stockout_days,
        )
        summary += ' ' + _(
            "Error diario medio de referencia (últimos 7 días): %(error)s. "
            "Referencia calculada con los 23 días anteriores. "
            "no mide el error del ajuste estacional.",
            error=round(mae, 2),
        )
        supplier = seller.partner_id.display_name if seller else _(
            "Sin proveedor vigente; se usa el plazo alternativo."
        )
        warning = []
        if observed_lead is not None:
            warning.append(_(
                "Plazo observado en recepciones completas: %(days)s días.",
                days=round(observed_lead, 1),
            ))
        if lead == 180:
            warning.append(_(
                "La proyección limita el plazo de entrega a 180 días."
            ))
        if self.create_date and (today - self.create_date.date()).days < 30:
            warning.append(_(
                "Producto nuevo: el historial y el error de referencia "
                "todavía cubren menos de 30 días."
            ))
        if not samples:
            warning.append(_("Sin días disponibles para estimar demanda."))
        if shortage is not None and shortage < lead:
            warning.append(_(
                "Se prevé un faltante antes de la llegada de una nueva compra."
            ))
        if self.dashboard_shelf_life_days and quantity > (
            rate * self.dashboard_shelf_life_days
        ):
            warning.append(_(
                "La compra recomendada supera la demanda durante la vida útil."
            ))
        if not all(self.env[name].has_access('read') for name in (
            'pos.order.line', 'sale.order.line', 'stock.move',
            'product.supplierinfo',
        )):
            warning.append(_(
                "Predicción parcial: faltan permisos para consultar "
                "todas las fuentes."
            ))
        self.dashboard_plan_html = (
            Markup('<p>%s</p><p>%s</p><p class="text-warning">%s</p>')
            % (summary, supplier, ' '.join(warning))
            + Markup('<p class="text-muted">%s</p>') % _(
                "Saldos sin la nueva compra. Los días agotados se estiman con "
                "movimientos diarios; las salidas confirmadas sustituyen la "
                "demanda estimada hasta su cantidad. El plazo proviene de "
                "la ficha del proveedor. Cantidades en unidad de inventario."
            )
            + Markup('<table class="table table-sm"><thead><tr>'
                     '<th>%s</th><th>%s</th><th>%s</th><th>%s</th>'
                     '</tr></thead><tbody>') % (
                         _("Fecha"), _("Entradas"), _("Demanda"), _("Saldo"),
                     )
            + Markup('').join(
                Markup('<tr><td>%s</td><td>%.2f</td><td>%.2f</td>'
                       '<td>%.2f</td></tr>') % (
                           today + timedelta(days=day), inc, demand, stock,
                       )
                for day, inc, demand, stock in rows
            )
            + Markup('</tbody></table>')
        )
