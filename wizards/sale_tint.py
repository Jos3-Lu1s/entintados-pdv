from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.tools.misc import formatLang

from ..models.sale_tint import _tint_base_share
from ..utils.origin_badge import format_discount_percent


class SaleTintWizard(models.TransientModel):
    _name = 'sale.tint.wizard'
    _description = 'Agregar una fórmula de entintado en ventas'

    order_id = fields.Many2one('sale.order', required=True, readonly=True)
    gallery_id = fields.Many2one('tint.gallery', string='Carta de colores')
    color_id = fields.Many2one('tint.color', string='Color')
    formula_id = fields.Many2one('tint.color.formula', string='Fórmula / presentación', required=True)
    base_id = fields.Many2one('product.product', string='Base de pintura', required=True)
    quantity = fields.Integer(string='Número de envases', default=1, required=True)
    base_type_id = fields.Many2one(related='formula_id.base_type_id')
    size_id = fields.Many2one(related='formula_id.size_id')
    line_id = fields.Many2one(related='base_id.lines_product_id')
    scheme_id = fields.Many2one(related='base_id.scheme_id')
    color_code = fields.Char(related='formula_id.color_id.code', string='Código del color')
    currency_id = fields.Many2one(related='order_id.currency_id')
    unit_price = fields.Monetary(string='Productos por envase', compute='_compute_price')
    amount_untaxed = fields.Monetary(string='Subtotal', compute='_compute_price')
    amount_tax = fields.Monetary(string='Impuestos', compute='_compute_price')
    amount_total = fields.Monetary(string='Total del entintado', compute='_compute_price')
    preview_html = fields.Html(string='Productos del entintado', compute='_compute_price')
    price_notice = fields.Char(compute='_compute_price')
    recipe = fields.Text(string='Fórmula por envase', compute='_compute_recipe')
    warehouse_id = fields.Many2one(related='order_id.warehouse_id', string='Almacén de la cotización')
    stock_filter = fields.Selection([
        ('all', 'Todas'), ('available', 'Con existencias'), ('unavailable', 'Sin existencias'),
    ], string='Mostrar bases', default='all', required=True)
    available_base_ids = fields.Many2many('product.product', compute='_compute_base_choices')
    base_choices_html = fields.Html(compute='_compute_base_choices')

    @api.depends('formula_id.active', 'formula_id.color_id.active', 'formula_id.line_ids',
                 'formula_id.fits', 'stock_filter', 'order_id.partner_id', 'order_id.company_id',
                 'order_id.fiscal_position_id', 'order_id.currency_id', 'order_id.pricelist_id',
                 'quantity', 'warehouse_id')
    def _compute_base_choices(self):
        for wizard in self:
            bases = wizard._compatible_bases()
            stock = wizard._warehouse_availability(bases)
            if stock and wizard.stock_filter != 'all':
                in_stock = wizard.stock_filter == 'available'
                bases = bases.filtered(lambda product: (stock.get(product.id, 0) > 0) == in_stock)
            wizard.available_base_ids = bases
            wizard.base_choices_html = False
            if not bases:
                continue
            rows = []
            for base in bases:
                details = wizard.order_id._tint_price_details(wizard.formula_id, base, wizard._containers())
                rows.append((
                    base.display_name, base.scheme_id.display_name or '—', base.lines_product_id.display_name or '—',
                    formatLang(wizard.env, stock[base.id], digits=2) if base.id in stock else '—',
                    wizard._money(details['minimum']) if details['minimum'] else '—',
                    wizard._money(details['maximum']) if details['maximum'] else '—',
                    wizard._money(details['price']),
                ))
            headings = (_('Base'), _('Esquema'), _('Línea'), _('Disponible'), _('Mínimo'), _('Máximo'),
                        _('Precio por envase'))
            wizard.base_choices_html = self._html_table(headings, rows, numeric_from=3)

    @api.onchange('stock_filter', 'warehouse_id')
    def _onchange_stock_filter(self):
        if self.base_id and self.base_id.id not in self.available_base_ids.ids:
            self.base_id = False

    def _warehouse_availability(self, products):
        self.ensure_one()
        if not products or not self.warehouse_id:
            return {}
        products = products.with_company(self.order_id.company_id).with_context(
            warehouse_id=self.warehouse_id.id, warehouse=self.warehouse_id.id,
        )
        return {product.id: product.free_qty for product in products}

    def _containers(self):
        """Envases con los que se evalúa la cantidad mínima de la tarifa."""
        self.ensure_one()
        return max(self.quantity, 1)

    def _money(self, amount):
        return formatLang(self.env, amount, currency_obj=self.currency_id)

    def _sale_taxes(self, product):
        order = self.order_id
        return order.fiscal_position_id.map_tax(product.taxes_id._filter_taxes_by_company(order.company_id))

    @api.model
    def _html_table(self, headings, rows, numeric_from):
        """Render a compact table whose first cell is the row header; columns from
        ``numeric_from`` on are right-aligned."""
        def render(values, first, cell, numeric):
            return Markup('<tr>%s</tr>') % Markup('').join(
                (first if index == 0 else numeric if index >= numeric_from else cell) % value
                for index, value in enumerate(values))
        head = render(headings, Markup('<th>%s</th>'), Markup('<th>%s</th>'), Markup('<th class="text-end">%s</th>'))
        body = Markup('').join(
            render(values, Markup('<th scope="row">%s</th>'), Markup('<td>%s</td>'), Markup('<td class="text-end">%s</td>'))
            for values in rows)
        return Markup('<div class="table-responsive"><table class="table table-sm align-middle mb-0">'
                      '<thead>%s</thead><tbody>%s</tbody></table></div>') % (head, body)

    @api.depends('formula_id', 'base_id', 'quantity', 'warehouse_id', 'order_id.partner_id',
                 'order_id.fiscal_position_id', 'order_id.currency_id', 'order_id.pricelist_id')
    def _compute_price(self):
        point = self.env.ref('entintados_pdv.uom_tint_point')
        for wizard in self:
            wizard.unit_price = 0
            wizard.amount_untaxed = wizard.amount_tax = wizard.amount_total = 0
            wizard.preview_html = False
            wizard.price_notice = False
            if not wizard.formula_id or not wizard.base_id:
                continue
            items = [(wizard.base_id, wizard.base_id.uom_id, 1)] + [
                (dose.colorant_id, point, dose.points) for dose in wizard.formula_id.line_ids.sorted('sequence')]
            stock = wizard._warehouse_availability(wizard.base_id | wizard.formula_id.line_ids.colorant_id)
            rows = []
            quantity = max(wizard.quantity, 0)
            order = wizard.order_id
            details = order._tint_price_details(wizard.formula_id, wizard.base_id, wizard._containers())
            # El acuerdo como lo tomará la línea: el de la base, sobre la parte de la base.
            share = _tint_base_share(*order._tint_list_prices(wizard.formula_id, wizard.base_id))
            details = dict(details, agreement=order._tint_effective_agreement(details['agreement'], share))
            base_taxes = wizard._sale_taxes(wizard.base_id)
            for product, uom, per_container in items:
                is_base = product == wizard.base_id
                price = details['base_price'] if is_base else order._tint_component_price(product, uom)
                taxes = base_taxes if is_base else wizard._sale_taxes(product)
                total_qty = per_container * quantity
                amounts = taxes.compute_all(price, wizard.currency_id, total_qty,
                                            product=product, partner=order.partner_id)
                available = (formatLang(wizard.env, product.uom_id._compute_quantity(
                    stock[product.id], uom, round=False), digits=4) if product.id in stock else '—')
                rows.append((
                    product.display_name, '%s %s' % (formatLang(wizard.env, total_qty, digits=4), uom.display_name),
                    available, wizard._money(price), wizard._money(amounts['total_excluded']),
                ))
            # El descuento del acuerdo va en la línea: el total es el que tendrá el pedido.
            net_price = details['price'] - wizard._agreement_discount_amount(details)
            charged = base_taxes.compute_all(net_price, wizard.currency_id, quantity,
                                             product=wizard.base_id, partner=order.partner_id)
            wizard.unit_price = details['price']
            wizard.amount_untaxed = charged['total_excluded']
            wizard.amount_total = charged['total_included']
            wizard.amount_tax = charged['total_included'] - charged['total_excluded']
            headings = (_('Producto'), _('Cantidad total'), _('Disponible'), _('Precio unitario'),
                        _('Subtotal de referencia'))
            wizard.preview_html = (Markup('<h4 class="h6">%s</h4>') % _('Precio por envase')
                                   + self._html_table((_('Concepto'), _('Por envase')),
                                                      wizard._price_breakdown(details), numeric_from=1)
                                   + Markup('<h4 class="h6 mt-3">%s</h4>') % _('Componentes')
                                   + self._html_table(headings, rows, numeric_from=1))
            status = {
                'min': _('Ajustado al mínimo'),
                'max': _('Ajustado al máximo'),
                'fixed': _('Precio fijo de acuerdo del entintado'),
                'pricelist_fixed': _('Precio fijo de la tarifa'),
            }.get(details['status'])
            limits = [label for label in (wizard._pricelist_rule_label(details), status,
                                          wizard._agreement_discount_label(details)) if label]
            if details['minimum']:
                limits.append(_('Mínimo %(price)s', price=wizard._money(details['minimum'])))
            if details['maximum']:
                limits.append(_('Máximo %(price)s', price=wizard._money(details['maximum'])))
            wizard.price_notice = ' · '.join(limits)

    def _pricelist_rule_label(self, details):
        rule = self.env['product.pricelist.item'].browse(details['pricelist_rule_id'])
        if not rule:
            return False
        return _('Tarifa «%(pricelist)s»: %(rule)s', pricelist=self.order_id.pricelist_id.name, rule=rule.name)

    def _agreement_discount_label(self, details):
        """Texto del acuerdo de descuento que toma el entintado, o falso si no tiene."""
        agreement = details['agreement']
        if agreement['type'] != 'discount':
            return False
        if agreement['scope'] == 'base':
            return _('Acuerdo de la base: %(name)s %(discount)s (%(effective)s del entintado)',
                     name=agreement['base_name'],
                     discount=format_discount_percent(agreement['base_discount']),
                     effective=format_discount_percent(agreement['discount']))
        return _('Acuerdo %(agreement)s', agreement=agreement['origin_label'])

    def _agreement_discount_amount(self, details):
        """Importe por envase que descuenta el acuerdo del cliente."""
        if details['agreement']['type'] != 'discount':
            return 0.0
        return details['price'] * details['agreement']['discount'] / 100

    def _price_breakdown(self, details):
        """Renglones del precio por envase: lista, tarifa, ajuste al rango, precio unitario y el
        descuento del acuerdo con el precio neto."""
        self.ensure_one()
        if details['status'] == 'fixed':
            return [(_('Precio fijo de acuerdo'), self._money(details['price']))]
        rows = []
        if details['base_fixed_price']:
            rows.append((_('Base (precio fijo de acuerdo)'), self._money(details['base_price'])))
        rows.append((_('Precio de lista (base más colorantes)'), self._money(details['list_price'])))
        rule_label = self._pricelist_rule_label(details)
        if rule_label:
            rows.append((rule_label, self._money(details['pricelist_price'] - details['list_price'])))
        adjustment = {'min': _('Ajuste al mínimo de la presentación'),
                      'max': _('Ajuste al máximo de la presentación')}.get(details['status'])
        if adjustment:
            rows.append((adjustment, self._money(details['price'] - details['pricelist_price'])))
        rows.append((_('Precio por envase'), self._money(details['price'])))
        agreement_label = self._agreement_discount_label(details)
        if agreement_label:
            discount = self._agreement_discount_amount(details)
            rows.append((agreement_label, self._money(-discount)))
            rows.append((_('Precio neto por envase'), self._money(details['price'] - discount)))
        return rows

    @api.depends('formula_id')
    def _compute_recipe(self):
        for wizard in self:
            wizard.recipe = '\n'.join(
                '%s: %s puntos' % (dose.colorant_id.display_name, dose.points)
                for dose in wizard.formula_id.line_ids)

    def _compatible_bases(self):
        self.ensure_one()
        formula = self.formula_id
        if (not formula or not self.order_id or not formula.active or not formula.color_id.active
                or not formula.line_ids or not formula.fits):
            return self.env['product.product']
        domain = [('sale_ok', '=', True), ('is_storable', '=', True), ('tint_role', '=', 'base'),
                  ('tint_base_type_id', '=', formula.base_type_id.id), ('tint_size_id', '=', formula.size_id.id),
                  '|', ('company_id', '=', False), ('company_id', '=', self.order_id.company_id.id)]
        return self.env['product.product'].search(domain)

    @api.onchange('gallery_id')
    def _onchange_gallery(self):
        if self.color_id and self.gallery_id and self.color_id.gallery_id != self.gallery_id:
            self.color_id = self.formula_id = self.base_id = False

    @api.onchange('color_id')
    def _onchange_color(self):
        if self.formula_id.color_id != self.color_id:
            self.formula_id = self.base_id = False
        if self.color_id and not self.formula_id:
            formulas = self.env['tint.color.formula'].search([
                ('color_id', '=', self.color_id.id), ('color_id.active', '=', True),
                ('active', '=', True), ('line_ids', '!=', False), ('fits', '=', True),
            ], limit=2)
            if len(formulas) == 1:
                self.formula_id = formulas
                self._onchange_formula()

    @api.onchange('formula_id')
    def _onchange_formula(self):
        if self.formula_id:
            self.color_id = self.formula_id.color_id
            self.gallery_id = self.formula_id.gallery_id
        bases = self.env['product.product'].browse(self.available_base_ids.ids)
        if self.base_id not in bases:
            self.base_id = bases if len(bases) == 1 else False

    def action_apply(self):
        self.ensure_one()
        self.order_id._apply_tint(self.formula_id, self.base_id, self.quantity)
        return {'type': 'ir.actions.act_window_close'}
