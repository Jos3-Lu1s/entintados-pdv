from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.tools.misc import formatLang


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
    total_price = fields.Monetary(string='Productos seleccionados', compute='_compute_price')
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
                 'order_id.fiscal_position_id', 'order_id.currency_id', 'warehouse_id')
    def _compute_base_choices(self):
        for wizard in self:
            bases = wizard._compatible_bases()
            stock = wizard._warehouse_availability(bases)
            if stock and wizard.stock_filter == 'available':
                bases = bases.filtered(lambda product: stock.get(product.id, 0) > 0)
            elif stock and wizard.stock_filter == 'unavailable':
                bases = bases.filtered(lambda product: stock.get(product.id, 0) <= 0)
            wizard.available_base_ids = bases
            wizard.base_choices_html = False
            if not bases:
                continue
            def money(amount):
                return formatLang(wizard.env, amount, currency_obj=wizard.currency_id)
            rows = []
            for base in bases:
                details = wizard.order_id._tint_price_details(wizard.formula_id, base)
                rows.append(Markup('<tr><th scope="row">%s</th><td>%s</td><td>%s</td><td class="text-end">%s</td>'
                                   '<td class="text-end">%s</td><td class="text-end">%s</td>'
                                   '<td class="text-end">%s</td></tr>') % (
                    base.display_name, base.scheme_id.display_name or '—', base.lines_product_id.display_name or '—',
                    formatLang(wizard.env, stock[base.id], digits=2) if base.id in stock else '—',
                    money(details['minimum']) if details['minimum'] else '—',
                    money(details['maximum']) if details['maximum'] else '—',
                    money(details['price']),
                ))
            headings = (_('Base'), _('Esquema'), _('Línea'), _('Disponible'), _('Mínimo'), _('Máximo'),
                        _('Precio por envase'))
            wizard.base_choices_html = Markup(
                '<div class="table-responsive"><table class="table table-sm align-middle mb-0">'
                '<thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>'
            ) % (Markup('').join(Markup('<th>%s</th>') % label for label in headings), Markup('').join(rows))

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

    @api.depends('formula_id', 'base_id', 'quantity', 'warehouse_id', 'order_id.partner_id',
                 'order_id.fiscal_position_id', 'order_id.currency_id')
    def _compute_price(self):
        point = self.env.ref('entintados_pdv.uom_tint_point')
        for wizard in self:
            wizard.unit_price = wizard.total_price = 0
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
            details = order._tint_price_details(wizard.formula_id, wizard.base_id)
            money = lambda value: formatLang(wizard.env, value, currency_obj=wizard.currency_id)
            for product, uom, per_container in items:
                price = (details['base_price'] if product == wizard.base_id
                         else order._tint_component_price(product, uom))
                taxes = order.fiscal_position_id.map_tax(product.taxes_id._filter_taxes_by_company(order.company_id))
                amounts = taxes.compute_all(price, wizard.currency_id, per_container * quantity,
                                            product=product, partner=order.partner_id)
                available = (product.uom_id._compute_quantity(stock[product.id], uom, round=False)
                             if product.id in stock else None)
                rows.append(Markup('<tr><th scope="row">%s</th><td class="text-end">%s %s</td>'
                                   '<td class="text-end">%s</td><td class="text-end">%s</td>'
                                   '<td class="text-end">%s</td></tr>') % (
                    product.display_name, formatLang(wizard.env, per_container * quantity, digits=4),
                    uom.display_name, (formatLang(wizard.env, available, digits=4)
                                       if available is not None else '—'),
                    money(price), money(amounts['total_excluded'])))
            unit = details['price']
            base_taxes = order.fiscal_position_id.map_tax(wizard.base_id.taxes_id._filter_taxes_by_company(order.company_id))
            charged = base_taxes.compute_all(unit, wizard.currency_id, quantity,
                                            product=wizard.base_id, partner=order.partner_id)
            wizard.unit_price = unit
            wizard.total_price = unit * quantity
            wizard.amount_untaxed = charged['total_excluded']
            wizard.amount_total = charged['total_included']
            wizard.amount_tax = charged['total_included'] - charged['total_excluded']
            wizard.preview_html = Markup('<div class="table-responsive"><table class="table table-sm align-middle mb-0">'
                '<thead><tr><th>Producto</th><th class="text-end">Cantidad total</th>'
                '<th class="text-end">Disponible</th><th class="text-end">Precio unitario</th>'
                '<th class="text-end">Subtotal de referencia</th></tr></thead>'
                '<tbody>%s</tbody></table></div>') % Markup('').join(rows)
            limits = []
            if details['minimum']:
                limits.append(_('Mínimo %(price)s', price=money(details['minimum'])))
            if details['maximum']:
                limits.append(_('Máximo %(price)s', price=money(details['maximum'])))
            status = {
                'min': _('Ajustado al mínimo'),
                'max': _('Ajustado al máximo'),
                'fixed': _('Precio fijo acordado para la base'),
            }.get(details['status'])
            if status:
                limits.insert(0, status)
            wizard.price_notice = ' · '.join(limits)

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
