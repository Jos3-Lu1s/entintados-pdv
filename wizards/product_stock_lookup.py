from odoo import api, Command, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_round


class ProductStockLookup(models.TransientModel):
    _name = 'product.stock.lookup'
    _description = 'Existencias de un producto por almacén'
    _check_company_auto = True

    product_tmpl_id = fields.Many2one('product.template', string='Plantilla', readonly=True)
    product_id = fields.Many2one('product.product', string='Producto', check_company=True)
    product_uom_id = fields.Many2one(related='product_id.uom_id', string='Unidad')
    company_id = fields.Many2one('res.company', string='Compañía', required=True, default=lambda self: self.env.company)
    sale_order_id = fields.Many2one('sale.order', string='Orden de venta', readonly=True, check_company=True)
    sale_line_id = fields.Many2one('sale.order.line', string='Producto / entintado', check_company=True)
    order_product_ids = fields.Many2many('product.product', compute='_compute_order_products')
    product_page = fields.Integer(compute='_compute_order_products')
    product_page_count = fields.Integer(compute='_compute_order_products')
    product_page_label = fields.Char(compute='_compute_order_products')
    requested_qty = fields.Float(string='Cantidad pendiente de la orden', digits='Product Unit', compute='_compute_order_products')
    order_warehouse_id = fields.Many2one(related='sale_order_id.warehouse_id', string='Almacén de la orden')
    warehouse_id = fields.Many2one('stock.warehouse', string='Almacén', check_company=True)
    has_tint = fields.Boolean(compute='_compute_stock', compute_sudo=False, store=True)
    line_ids = fields.One2many(
        'product.stock.lookup.line', 'wizard_id', compute='_compute_stock', compute_sudo=False, store=True,
    )
    total_on_hand = fields.Float(string='Existencia física', digits='Product Unit',
                                 compute='_compute_stock', compute_sudo=False, store=True)
    total_reserved = fields.Float(string='Reservado', digits='Product Unit',
                                  compute='_compute_stock', compute_sudo=False, store=True)
    total_available = fields.Float(string='Disponible', digits='Product Unit',
                                   compute='_compute_stock', compute_sudo=False, store=True)

    @api.depends('sale_order_id.order_line.product_id', 'sale_order_id.order_line.product_uom_qty',
                 'sale_order_id.order_line.qty_delivered', 'sale_order_id.order_line.product_uom_id',
                 'product_id', 'sale_line_id')
    def _compute_order_products(self):
        for wizard in self:
            lines = wizard.sale_order_id.order_lines_for_stock_check() if wizard.sale_order_id else self.env['sale.order.line']
            products = lines.product_id
            wizard.order_product_ids = products
            current = wizard.product_id or products[:1]
            wizard.product_page_count = len(products)
            wizard.product_page = products.ids.index(current.id) + 1 if current in products else 0
            wizard.product_page_label = _(
                'Producto %(page)s de %(total)s', page=wizard.product_page, total=len(products),
            ) if products else False
            if wizard.sale_line_id:
                lines &= wizard.sale_line_id
            wizard.requested_qty = sum(line.product_uom_id._compute_quantity(
                max(line.product_uom_qty - line.qty_delivered, 0), current.uom_id, round=False)
                for line in lines if line.product_id == current)

    def _check_scope(self):
        self.ensure_one()
        if self.company_id not in self.env.companies:
            raise AccessError(_('Selecciona una compañía habilitada en tu sesión.'))
        if self.product_id:
            self.product_id.check_access('read')
            if not self.product_id.is_storable:
                raise UserError(_('La consulta de existencias es para productos inventariables.'))
            if self.product_id.company_id and self.product_id.company_id != self.company_id:
                raise ValidationError(_('El producto pertenece a otra compañía.'))
            if self.product_tmpl_id and self.product_id.product_tmpl_id != self.product_tmpl_id:
                raise ValidationError(_('Selecciona una variante de la plantilla consultada.'))
        if self.warehouse_id:
            self.warehouse_id.check_access('read')
            if self.warehouse_id.company_id != self.company_id:
                raise ValidationError(_('El almacén pertenece a otra compañía.'))
        if self.sale_order_id:
            self.sale_order_id.check_access('read')
            if self.product_id and self.product_id not in self.sale_order_id.order_line.product_id:
                raise ValidationError(_('Selecciona uno de los productos de esta orden de venta.'))
        if self.sale_line_id:
            self.sale_line_id.check_access('read')
            if (self.sale_line_id.order_id != self.sale_order_id
                    or self.sale_line_id.product_id != self.product_id
                    or self.sale_line_id not in self.sale_order_id.order_lines_for_stock_check()):
                raise ValidationError(_('Selecciona un producto o entintado de esta orden de venta.'))

    @api.constrains('product_id', 'product_tmpl_id', 'company_id', 'warehouse_id', 'sale_order_id',
                    'sale_line_id')
    def _check_lookup_scope(self):
        for wizard in self:
            wizard._check_scope()

    @api.onchange('sale_line_id')
    def _onchange_sale_line(self):
        if self.sale_order_id:
            self.product_id = self.sale_line_id.product_id

    @api.onchange('product_id')
    def _onchange_lookup_product(self):
        if self.sale_line_id and self.sale_line_id.product_id != self.product_id:
            self.sale_line_id = False

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            line_id = values.get('sale_line_id', self.env.context.get('default_sale_line_id'))
            if line_id:
                values['product_id'] = self.env['sale.order.line'].browse(line_id).product_id.id
        return super().create(vals_list)

    def write(self, values):
        if values.get('sale_line_id'):
            values = dict(values, product_id=self.env['sale.order.line'].browse(values['sale_line_id']).product_id.id)
        elif 'product_id' in values and 'sale_line_id' not in values:
            values = dict(values, sale_line_id=False)
        return super().write(values)

    @api.onchange('company_id')
    def _onchange_company(self):
        if self.warehouse_id.company_id != self.company_id:
            self.warehouse_id = False
        if self.product_id.company_id and self.product_id.company_id != self.company_id:
            self.product_id = False

    def _lookup_components(self, product=None, lines=None):
        """Read the frozen order recipe; never rebuild it from today's formula."""
        self.ensure_one()
        base = product or self.product_id
        if lines is None:
            lines = self.sale_order_id.order_lines_for_stock_check().filtered(
                lambda line: line.product_id == base) if self.sale_order_id else self.env['sale.order.line']
            if self.sale_line_id:
                lines &= self.sale_line_id
        tinted = lines.filtered(lambda line: line._tint_recipe().get('base_id') == base.id)
        components = {base: {'quantity': sum(line.product_uom_id._compute_quantity(
            max(line.product_uom_qty - line.qty_delivered, 0), base.uom_id, round=False)
            for line in lines), 'kind': 'base' if tinted else 'product', 'colors': []}}
        if not tinted:
            return False, components
        point = self.env.ref('entintados_pdv.uom_tint_point')

        def add(product, quantity, color):
            product.check_access('read')
            if product.company_id and product.company_id != self.company_id:
                raise ValidationError(_('Un componente del entintado pertenece a otra compañía.'))
            item = components.setdefault(product, {'quantity': 0, 'kind': 'colorant', 'colors': []})
            item['quantity'] += quantity
            if color and color not in item['colors']:
                item['colors'].append(color)

        for line in tinted:
            recipe = line._tint_recipe()
            color = self.sale_order_id._tint_color_description(recipe)
            if color not in components[base]['colors']:
                components[base]['colors'].append(color)
            pending = max(line.product_uom_qty - line.qty_delivered, 0)
            for dose in recipe.get('doses', []):
                product = self.env['product.product'].browse(dose['product_id']).exists()
                if not product:
                    raise UserError(_('No se encontró un colorante de la receta guardada.'))
                add(product, point._compute_quantity(dose['points'] * pending, product.uom_id, round=False), color)
        return True, components

    def _lookup_order_components(self):
        components = {}
        has_tint = False
        for product, lines in self.sale_order_id.order_lines_for_stock_check().grouped('product_id').items():
            tinted, items = self._lookup_components(product, lines)
            has_tint |= tinted
            for component, values in items.items():
                row = components.setdefault(component, {
                    'quantity': 0, 'kind': values['kind'], 'colors': [],
                })
                row['quantity'] += values['quantity']
                row['colors'] = list(dict.fromkeys(row['colors'] + values['colors']))
                if row['kind'] == 'product':
                    row['kind'] = values['kind']
        return has_tint, components

    def _warehouse_component_stock(self, warehouse, product_ids, quants):
        amounts = quants._read_group([
            ('product_id', 'in', product_ids), ('company_id', '=', warehouse.company_id.id),
            ('location_id', 'child_of', warehouse.view_location_id.id),
            ('location_id.usage', '=', 'internal'),
        ], ['product_id'], ['quantity:sum', 'reserved_quantity:sum'])
        return {product.id: (quantity or 0, reserved or 0) for product, quantity, reserved in amounts}

    def _get_order_shortages(self):
        _has_tint, components = self._lookup_order_components()
        stock = self._warehouse_component_stock(
            self.sale_order_id.warehouse_id, [product.id for product in components], self.env['stock.quant'],
        )
        shortages = {}
        for product, values in components.items():
            physical, reserved = stock.get(product.id, (0, 0))
            shortage = float_round(
                max(values['quantity'] - max(physical - reserved, 0), 0),
                precision_rounding=product.uom_id.rounding,
            )
            if product.uom_id.compare(shortage, 0) > 0:
                shortages[product] = shortage
        return shortages

    @api.depends('product_id', 'company_id', 'warehouse_id', 'sale_order_id', 'sale_line_id',
                 'sale_order_id.order_line.product_id', 'sale_order_id.order_line.product_uom_qty',
                 'sale_order_id.order_line.product_uom_id',
                 'sale_order_id.order_line.qty_delivered', 'sale_order_id.order_line.tint_snapshot')
    def _compute_stock(self):
        for wizard in self:
            wizard.total_on_hand = wizard.total_reserved = wizard.total_available = 0
            wizard.has_tint = False
            page_product = wizard.product_id or wizard.order_product_ids[:1]
            if not page_product or not wizard.company_id:
                wizard.line_ids = [Command.clear()]
                continue
            wizard._check_scope()
            wizard.has_tint, components = wizard._lookup_components(page_product)
            stock_env = wizard.env
            if wizard.sale_order_id:
                companies = wizard.env.user.company_ids
                stock_env = wizard.with_context(
                    allowed_company_ids=(wizard.env.company | companies).ids,
                ).env
                warehouses = stock_env['stock.warehouse'].search([
                    ('company_id', 'in', companies.ids),
                ], order='name, id')
            else:
                warehouses = wizard.warehouse_id or self.env['stock.warehouse'].search([
                    ('company_id', '=', wizard.company_id.id)], order='name, id')
            commands = []
            for warehouse in warehouses:
                stock = wizard._warehouse_component_stock(
                    warehouse, [product.id for product in components],
                    stock_env['stock.quant'].with_company(warehouse.company_id))
                for product, component in components.items():
                    on_hand, reserved = stock.get(product.id, (0, 0))
                    available = on_hand - reserved
                    commands.append(Command.create({'warehouse_id': warehouse.id, 'product_id': product.id,
                        'component_kind': component['kind'], 'color_names': ', '.join(filter(None, component['colors'])),
                        'required_qty': component['quantity'], 'on_hand': on_hand, 'reserved': reserved,
                        'available': available, 'shortage': product.uom_id.compare(component['quantity'], available) > 0}))
                    # Existing totals always describe the selected product, never mixed units.
                    if product == page_product:
                        wizard.total_on_hand += on_hand
                        wizard.total_reserved += reserved
                        wizard.total_available += available
            wizard.line_ids = [Command.clear(), *commands]

    def action_request_supply(self):
        return self._notify_supply_request(self._ensure_supply_request())

    def _ensure_supply_request(self, *, automatic=False):
        self.ensure_one()
        self.check_access('read')
        self._check_scope()
        order = self.sale_order_id
        if not order:
            raise UserError(_('Abre la disponibilidad desde una cotización.'))
        order.check_access('write')
        self.env['res.company']._with_locked_records(order)
        order.invalidate_recordset(['state', 'warehouse_id'])
        self._check_scope()
        if order.company_id != self.company_id:
            raise UserError(_('La compañía de la consulta debe coincidir con la de la cotización.'))
        if order._is_direct_seller_order():
            direct_warehouse = order.company_id.sudo().direct_seller_warehouse_id
            if not direct_warehouse or not direct_warehouse.active:
                raise UserError(_('Configura el almacén de vendedores directos en Sucursales de resurtido.'))
            if order.warehouse_id != direct_warehouse:
                raise UserError(_('Para enviar el faltante de esta venta, el almacén de la orden debe ser %s.',
                                  direct_warehouse.display_name))
        can_request = order.state in ('draft', 'sent') or (order.state == 'sale' and order.delivery_waiting_stock)
        if not can_request or not order.warehouse_id:
            raise UserError(_('Envía el faltante desde una cotización abierta o una orden pendiente de entrega con almacén asignado.'))

        # Ventas puede registrar el faltante validado sin acceso a la operación de Inventario.
        requests = self.env['branch.purchase.request'].sudo()
        request = requests.search([
            ('sale_order_id', '=', order.id),
            ('company_id', '=', order.company_id.id),
            ('state', 'not in', ('done', 'cancel')),
            ('remainder_closed', '=', False),
        ], limit=1)
        if not request or (request.state == 'draft' and not request.purchase_id and not request.picking_id):
            legacy = requests.search([
                ('sale_line_id.order_id', '=', order.id),
                ('sale_order_id', '=', False),
                ('company_id', '=', order.company_id.id),
                ('state', 'not in', ('done', 'cancel')),
                ('remainder_closed', '=', False),
            ], limit=1)
            if legacy:
                if automatic:
                    return legacy
                raise UserError(_('La cotización tiene un faltante por línea activo (%s). Ciérralo antes de enviar el faltante agrupado.', legacy.name))
            if request:
                self.env['res.company']._with_locked_records(request)
                request.invalidate_recordset(['state', 'purchase_id', 'picking_id', 'line_ids'])
                if request.state != 'draft' or request.purchase_id or request.picking_id:
                    return request
                if request.warehouse_id != order.warehouse_id:
                    raise UserError(_('El folio %s tiene otro almacén de destino. Revisa el folio antes de volver a enviar.', request.name))
            lines = []
            existing_lines = {line.product_id.id: line for line in request.line_ids}
            for product, shortage in self._get_order_shortages().items():
                previous = existing_lines.get(product.id)
                if not previous:
                    lines.append(Command.create({'product_id': product.id, 'quantity': shortage}))
                elif product.uom_id.compare(shortage, previous.quantity) > 0:
                    lines.append(Command.update(previous.id, {'quantity': shortage}))
            if request:
                if lines:
                    request.write({'line_ids': lines})
                return request
            if not lines:
                if automatic:
                    return request
                raise UserError(_('El almacén tiene existencias suficientes para la cotización.'))
            request = requests.with_company(order.company_id).create({
                'sale_order_id': order.id,
                # Evita que el valor por defecto de la consulta marque el folio agrupado como faltante por línea.
                'sale_line_id': False,
                'company_id': order.company_id.id,
                'warehouse_id': order.warehouse_id.id,
                'user_id': self.env.uid,
                'line_ids': lines,
            })
            order.message_post(body=_(
                'Se enviaron los faltantes de la orden a Resurtido entre sucursales en el folio %s.',
                request.name,
            ), subtype_xmlid='mail.mt_note')
        return request

    def _notify_supply_request(self, request):
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {
                'title': _('Solicitud de faltante'),
                'message': _('El folio %s está registrado en Resurtido entre sucursales.', request.name),
                'type': 'success',
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }


    def action_previous_product(self):
        return self._show_product_page(-1)

    def action_next_product(self):
        return self._show_product_page(1)

    def _show_product_page(self, offset):
        self.ensure_one()
        self._check_scope()
        index = self.product_page - 1 + offset
        if 0 <= index < self.product_page_count:
            self.write({'product_id': self.order_product_ids[index].id, 'sale_line_id': False})
        return self.action_refresh()

    def action_refresh(self):
        self.ensure_one()
        self._compute_stock()
        title = _('Disponibilidad por sucursal') if self.sale_order_id else _('Existencias por almacén')
        return {'type': 'ir.actions.act_window', 'name': title,
                'res_model': self._name, 'res_id': self.id, 'view_mode': 'form', 'target': 'new',
                'context': dict(self.env.context, dialog_size='large', allowed_company_ids=self.env.companies.ids)}


class ProductStockLookupLine(models.TransientModel):
    _name = 'product.stock.lookup.line'
    _description = 'Cantidades del producto por almacén'
    _order = 'id'

    wizard_id = fields.Many2one('product.stock.lookup', required=True, ondelete='cascade')
    warehouse_id = fields.Many2one('stock.warehouse', string='Almacén', readonly=True)
    warehouse_company_id = fields.Many2one(related='warehouse_id.company_id', string='Sucursal')
    product_id = fields.Many2one('product.product', string='Componente', readonly=True)
    product_uom_id = fields.Many2one(related='product_id.uom_id', string='Unidad')
    component_kind = fields.Selection([('product', 'Producto'), ('base', 'Base'), ('colorant', 'Colorante')], string='Tipo', readonly=True)
    color_names = fields.Char(string='Color del entintado', readonly=True)
    required_qty = fields.Float(string='Necesario pendiente', digits='Product Unit', readonly=True)
    shortage = fields.Boolean(string='Stock insuficiente', readonly=True)
    on_hand = fields.Float(string='Existencia física', digits='Product Unit', readonly=True)
    reserved = fields.Float(string='Reservado', digits='Product Unit', readonly=True)
    available = fields.Float(string='Disponible', digits='Product Unit', readonly=True)


class ProductStockLookupProduct(models.Model):
    _inherit = 'product.product'

    def action_view_stock_by_warehouse(self):
        self.ensure_one()
        return self._open_stock_lookup()

    def _open_stock_lookup(self, company=None, order=None):
        self.ensure_one()
        self.check_access('read')
        if not self.is_storable:
            raise UserError(_('Selecciona un producto inventariable.'))
        return {'type': 'ir.actions.act_window', 'name': _('Existencias por almacén'),
            'res_model': 'product.stock.lookup', 'view_mode': 'form', 'target': 'new',
            'context': {'default_product_id': self.id, 'default_product_tmpl_id': False if order else self.product_tmpl_id.id,
                'default_company_id': (company or self.company_id or self.env.company).id,
                'default_sale_order_id': order.id if order else False, 'dialog_size': 'large'}}


class ProductStockLookupTemplate(models.Model):
    _inherit = 'product.template'

    def action_view_stock_by_warehouse(self):
        self.ensure_one()
        self.check_access('read')
        if not self.is_storable:
            raise UserError(_('Selecciona un producto inventariable.'))
        if len(self.product_variant_ids) == 1:
            return self.product_variant_ids._open_stock_lookup()
        return {'type': 'ir.actions.act_window', 'name': _('Existencias por almacén'),
            'res_model': 'product.stock.lookup', 'view_mode': 'form', 'target': 'new',
            'context': {'default_product_tmpl_id': self.id,
                'default_company_id': (self.company_id or self.env.company).id, 'dialog_size': 'large'}}


class ProductStockLookupSaleLine(models.Model):
    _inherit = 'sale.order.line'

    @api.depends_context('stock_lookup_order_line')
    @api.depends('name', 'product_id', 'product_id.name', 'product_id.default_code',
                 'tint_snapshot', 'sequence', 'order_id.order_line')
    def _compute_display_name(self):
        if not self.env.context.get('stock_lookup_order_line'):
            return super()._compute_display_name()
        for line in self:
            if line.display_type or not line.product_id:
                super(ProductStockLookupSaleLine, line)._compute_display_name()
                continue
            color = line.order_id._tint_color_description(line._tint_recipe()) if line._tint_recipe() else ''
            label = ' + '.join(filter(None, [line.product_id.display_name, color]))
            number = list(line.order_id.order_line.filtered(lambda item: not item.display_type)).index(line) + 1
            line.display_name = _('%(product)s · Línea %(line)s', product=label, line=number)

    def action_view_stock_by_warehouse(self):
        self.ensure_one()
        self.check_access('read')
        if not self.product_id:
            raise UserError(_('Selecciona primero el producto de esta línea.'))
        action = self.product_id._open_stock_lookup(company=self.company_id, order=self.order_id)
        action['context']['default_sale_line_id'] = self.id
        return action


class ProductStockLookupSaleOrder(models.Model):
    _inherit = 'sale.order'

    def _is_direct_seller_order(self):
        self.ensure_one()
        return bool(self.user_id and self.company_id and self.env['hr.employee'].sudo().search_count([
            ('user_id', '=', self.user_id.id),
            ('company_id', '=', self.company_id.id),
            ('is_direct_seller', '=', True),
        ], limit=1))

    def _compute_warehouse_id(self):
        super()._compute_warehouse_id()
        for order in self:
            if (order.state in ('draft', 'sent') or not order.ids) and order._is_direct_seller_order():
                warehouse = order.company_id.sudo().direct_seller_warehouse_id
                if warehouse.active:
                    order.warehouse_id = warehouse.id

    branch_stock_request_ids = fields.One2many('branch.purchase.request', 'sale_order_id')
    branch_stock_request_count = fields.Integer(compute='_compute_branch_stock_request_count')
    hide_confirm_for_salesperson = fields.Boolean(compute='_compute_hide_confirm_for_salesperson')
    has_replenishment_shortages = fields.Boolean(compute='_compute_replenishment_shortages')

    @api.depends('state', 'warehouse_id', 'order_line.product_id',
                 'order_line.product_uom_qty', 'order_line.product_uom_id', 'order_line.qty_delivered',
                 'order_line.display_type', 'order_line.tint_snapshot')
    @api.depends_context('uid', 'company')
    def _compute_replenishment_shortages(self):
        is_salesperson = self.env.user.has_group('sales_team.group_sale_salesman')
        for order in self:
            order.has_replenishment_shortages = False
            if (is_salesperson and order.state in ('draft', 'sent')
                    and order.warehouse_id and order.order_lines_for_stock_check()):
                lookup = self.env['product.stock.lookup'].new({
                    'sale_order_id': order.id, 'company_id': order.company_id.id,
                })
                order.has_replenishment_shortages = bool(lookup._get_order_shortages())

    @api.depends_context('uid')
    def _compute_hide_confirm_for_salesperson(self):
        user = self.env.user
        hide_confirm = user.has_group('sales_team.group_sale_salesman') and not user.has_group(
            'sales_team.group_sale_manager',
        )
        for order in self:
            order.hide_confirm_for_salesperson = hide_confirm

    def _get_branch_stock_requests(self):
        self.ensure_one()
        return self.env['branch.purchase.request'].search([
            '|', ('sale_order_id', '=', self.id), ('sale_line_id.order_id', '=', self.id),
        ])

    @api.depends('branch_stock_request_ids')
    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_branch_stock_request_count(self):
        for order in self:
            order.branch_stock_request_count = (
                len(order._get_branch_stock_requests())
                if order.id and self.env['branch.purchase.request'].has_access('read') else 0
            )

    def action_view_branch_stock_requests(self):
        self.ensure_one()
        self.check_access('read')
        requests = self._get_branch_stock_requests()
        if len(requests) == 1:
            return requests.get_formview_action()
        return {
            'type': 'ir.actions.act_window', 'name': _('Solicitudes de resurtido'),
            'res_model': 'branch.purchase.request', 'view_mode': 'list,form',
            'domain': [('id', 'in', requests.ids)],
        }

    def action_check_branch_stock(self):
        return self._create_branch_stock_lookup().action_refresh()

    def action_generate_replenishment(self):
        self.ensure_one()
        self.check_access('write')
        if self.state not in ('draft', 'sent'):
            raise UserError(_('Genera el resurtido desde una cotización abierta.'))
        return self._create_branch_stock_lookup().action_request_supply()

    def _create_branch_stock_lookup(self):
        self.ensure_one()
        self.check_access('read')
        products = self.order_lines_for_stock_check().product_id.filtered('is_storable')
        lines = self.order_lines_for_stock_check()
        if not products:
            raise UserError(_('Agrega al menos un producto inventariable a la orden para consultar su disponibilidad.'))
        return self.env['product.stock.lookup'].with_context(
            default_sale_order_id=self.id,
            default_company_id=self.company_id.id,
            default_product_id=products[:1].id,
            default_sale_line_id=lines.id if len(lines) == 1 else False,
            default_product_tmpl_id=False,
            default_warehouse_id=False,
        ).create({})

    def _request_waiting_delivery_stock(self):
        wizard = self._create_branch_stock_lookup()
        wizard._ensure_supply_request(automatic=True)
        return wizard.action_refresh()
