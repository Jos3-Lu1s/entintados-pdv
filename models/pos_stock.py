from collections import defaultdict

from odoo import _, api, Command, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.float_utils import float_compare

_POS_DEFER_STOCK = object()


class ProductProduct(models.Model):
    _inherit = 'product.product'

    pos_stock_qty = fields.Float(compute='_compute_pos_stock_qty', string='Existencias TPV')

    @api.depends('free_qty', 'is_storable')
    @api.depends_context('location', 'company')
    def _compute_pos_stock_qty(self):
        for product in self:
            product.pos_stock_qty = product.free_qty if product.type == 'consu' and product.is_storable else 0

    @api.model
    def _load_pos_data_fields(self, config):
        return list(dict.fromkeys(super()._load_pos_data_fields(config) + ['is_storable', 'pos_stock_qty']))

    @api.model
    def _load_pos_data_read(self, records, config):
        records = records.with_company(config.company_id).with_context(
            location=config.picking_type_id.default_location_src_id.id)
        return super()._load_pos_data_read(records, config)

    def get_pos_stock(self, config_id):
        config = self.env['pos.config'].browse(config_id)
        config.check_access('read')
        self.check_access('read')
        products = self.with_company(config.company_id).with_context(
            location=config.picking_type_id.default_location_src_id.id)
        return {p.id: p.free_qty for p in products if p.type == 'consu' and p.is_storable}

    @api.model
    def get_pos_quotation_branch_stock(self, config_id, quantities, tint_points=None):
        if not self.env.user.has_group('point_of_sale.group_pos_user'):
            raise AccessError(_('Se requiere acceso al Punto de Venta.'))
        config = self.env['pos.config'].browse(config_id).exists()
        if not config or config.company_id not in self.env.companies:
            raise AccessError(_('Selecciona un Punto de Venta de una compañía habilitada.'))
        config.check_access('read')
        tint_points = tint_points or {}
        product_ids = {int(product_id) for product_id in quantities.keys() | tint_points.keys()}
        products = self.browse(sorted(product_ids)).exists()
        products.check_access('read')
        products = products.filtered(lambda product: product.is_storable
                                     and (not product.company_id or product.company_id in config.company_id.parent_ids))
        point = self.env.ref('entintados_pdv.uom_tint_point')
        required_by_product = {}
        for product in products:
            key = str(product.id)
            required = float(quantities.get(key, 0))
            if key in tint_points:
                if product.tint_role != 'colorant' or not product.uom_id._has_common_reference(point):
                    raise UserError(_('Revisa la unidad del colorante %s.') % product.display_name)
                required += point._compute_quantity(float(tint_points[key]), product.uom_id, round=False)
            required_by_product[product.id] = required
        if set(map(int, tint_points)) - required_by_product.keys():
            raise UserError(_('No se pudo consultar todos los colorantes de la fórmula.'))
        companies = self.env.user.company_ids
        warehouses = self.env['stock.warehouse'].sudo().search(
            [('company_id', 'in', companies.ids)], order='name, id')
        order_warehouse = config.picking_type_id.warehouse_id
        rows = []
        for warehouse in warehouses:
            lookup = self.env['product.stock.lookup'].new({'company_id': warehouse.company_id.id})
            applicable = products.filtered(lambda product: not product.company_id
                                          or product.company_id in warehouse.company_id.parent_ids)
            stock = lookup._warehouse_component_stock(warehouse, applicable.ids, self.env['stock.quant'].sudo())
            if warehouse == order_warehouse:
                location = config.picking_type_id.default_location_src_id
                stock = {product.id: (product.qty_available, product.qty_available - product.free_qty)
                         for product in applicable.sudo().with_company(config.company_id).with_context(location=location.id)}
            for product in products:
                required = required_by_product[product.id]
                on_hand, reserved = stock.get(product.id, (0, 0))
                available = on_hand - reserved
                rows.append({
                    'warehouse': warehouse.display_name, 'product': product.display_name,
                    'productId': product.id, 'isOrderWarehouse': warehouse.id == order_warehouse.id,
                    'uom': product.uom_id.name, 'required': required, 'onHand': on_hand,
                    'reserved': reserved, 'available': available,
                    'shortage': product.uom_id.compare(required, available) > 0,
                })
        return rows


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    pos_stock_qty = fields.Float(compute='_compute_pos_stock_qty', string='Existencias TPV')

    @api.depends('product_variant_ids.pos_stock_qty')
    @api.depends_context('location', 'company')
    def _compute_pos_stock_qty(self):
        for product in self:
            product.pos_stock_qty = sum(product.product_variant_ids.mapped('pos_stock_qty'))

    @api.model
    def _load_pos_data_fields(self, config):
        return list(dict.fromkeys(super()._load_pos_data_fields(config) + ['is_storable', 'pos_stock_qty']))

    @api.model
    def _load_pos_data_read(self, records, config):
        records = records.with_company(config.company_id).with_context(
            location=config.picking_type_id.default_location_src_id.id)
        return super()._load_pos_data_read(records, config)


class PosOrder(models.Model):
    _inherit = 'pos.order'

    stock_delivery_status = fields.Selection(
        [('waiting', 'Entrega pendiente por stock'), ('released', 'Entrega generada')],
        readonly=True, copy=False,
    )
    stock_request_ids = fields.One2many(
        'branch.purchase.request', 'pos_order_id', string='Solicitudes de resurtido',
        groups='stock.group_stock_user,purchase.group_purchase_user',
    )

    @api.model
    def _process_order(self, order, existing_order):
        values = dict(order)
        values.pop('stock_delivery_status', None)
        accepted = values.pop('pos_accept_pending_stock', False) is True
        processor = self.with_context(
            pos_defer_stock=(_POS_DEFER_STOCK, values.get('uuid')) if accepted else False,
        )
        existing_order = existing_order.with_env(processor.env) if existing_order else existing_order
        return super(PosOrder, processor)._process_order(values, existing_order)

    def _pos_stock_shortages(self):
        self.ensure_one()
        quantities = defaultdict(float)
        for line in self.lines.filtered(lambda l: l.qty > 0 and l.product_id.is_storable):
            quantities[line.product_id] += line.product_uom_id._compute_quantity(
                line.qty, line.product_id.uom_id, round=False)
        products = self.env['product.product'].browse([product.id for product in quantities])
        stock = products.sudo().with_company(self.company_id).with_context(
            location=self.config_id.picking_type_id.default_location_src_id.id)
        shortages = {}
        for product, stock_product in zip(products, stock):
            quantity = quantities[product]
            available = max(stock_product.free_qty, 0)
            if float_compare(quantity, available, precision_rounding=product.uom_id.rounding) > 0:
                shortages[product] = quantity - available
        return shortages

    def action_pos_order_paid(self):
        self.ensure_one()
        if not self.picking_ids and not self.stock_delivery_status and self._pos_stock_shortages():
            if self.env.context.get('pos_defer_stock') != (_POS_DEFER_STOCK, self.uuid):
                raise UserError(_('Faltan existencias. Abre Disponibilidad y elige Continuar con entrega pendiente antes de cobrar.'))
            self.stock_delivery_status = 'waiting'
        return super().action_pos_order_paid()

    def _force_create_picking_real_time(self):
        return bool(self.stock_delivery_status) or super()._force_create_picking_real_time()

    def _create_order_picking(self):
        if self.stock_delivery_status == 'waiting':
            return
        return super()._create_order_picking()

    def action_request_pos_stock(self):
        self.ensure_one()
        self.check_access('write')
        self.env['res.company']._with_locked_records(self)
        self.invalidate_recordset(['state', 'stock_delivery_status', 'lines'])
        warehouse = self.config_id.picking_type_id.warehouse_id
        waiting = self.state in ('paid', 'done', 'invoiced') and self.stock_delivery_status == 'waiting'
        if not warehouse or (self.state != 'draft' and not waiting):
            raise UserError(_('El ticket no tiene faltantes pendientes de tramitar.'))
        shortages = self._pos_stock_shortages()
        requests = self.env['branch.purchase.request'].sudo().with_company(self.company_id)
        request = requests.search([
            ('pos_order_id', '=', self.id), ('state', 'not in', ('done', 'cancel')),
        ], limit=1)
        if request and (request.picking_id or request.purchase_id or request.state != 'draft'):
            return request.name
        if not shortages:
            raise UserError(_('El almacén ya tiene existencias suficientes para el ticket.'))
        if request:
            by_product = {line.product_id.id: line for line in request.line_ids}
            commands = [Command.delete(line.id) for line in request.line_ids if line.product_id not in shortages]
            for product, quantity in shortages.items():
                line = by_product.get(product.id)
                commands.append(Command.update(line.id, {'quantity': quantity}) if line else
                                Command.create({'product_id': product.id, 'quantity': quantity}))
            request.line_ids = commands
        else:
            request = requests.create({
                'pos_order_id': self.id, 'warehouse_id': warehouse.id, 'company_id': self.company_id.id,
                'user_id': self.env.uid,
                'line_ids': [Command.create({'product_id': product.id, 'quantity': quantity})
                             for product, quantity in shortages.items()],
            })
        return request.name

    def action_release_pos_delivery(self):
        self.ensure_one()
        self.check_access('write')
        with self.env.cr.savepoint():
            self.env['res.company']._with_locked_records(self)
            self.invalidate_recordset(['state', 'stock_delivery_status', 'lines', 'picking_ids'])
            if self.state not in ('paid', 'done', 'invoiced') or self.stock_delivery_status != 'waiting':
                raise UserError(_('El ticket no tiene una entrega pendiente por stock.'))
            if self._pos_stock_shortages():
                return False
            self.stock_delivery_status = 'released'
            self._create_order_picking()
            if not self.picking_ids or (not self.shipping_date and any(
                    picking.state != 'done' for picking in self.picking_ids if picking.state != 'cancel')):
                raise UserError(_('No se pudo completar la entrega. Revisa la operación y los datos de inventario.'))
            self._compute_total_cost_in_real_time()
            return True

    def action_open_pos_stock_requests(self):
        self.ensure_one()
        self.check_access('read')
        return {
            'type': 'ir.actions.act_window', 'name': _('Solicitudes de resurtido'),
            'res_model': 'branch.purchase.request', 'view_mode': 'list,form',
            'domain': [('pos_order_id', '=', self.id)],
        }

    def action_release_pos_delivery_from_form(self):
        if not self.action_release_pos_delivery():
            raise UserError(_('Aún falta stock en el almacén del Punto de Venta. Consulta los faltantes antes de generar la entrega.'))
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    @api.depends('pos_order_line_ids.order_id.stock_delivery_status')
    def _compute_qty_delivered(self):
        super()._compute_qty_delivered()

    def _prepare_qty_delivered(self):
        quantities = super()._prepare_qty_delivered()
        for line in self.filtered(lambda item: item.product_id.type != 'service'):
            waiting = line.sudo().pos_order_line_ids.filtered(
                lambda pos_line: pos_line.order_id.stock_delivery_status == 'waiting'
                and pos_line.order_id.state not in ('draft', 'cancel') and not pos_line.order_id.picking_ids
            )
            if waiting:
                quantities[line] = quantities.get(line, 0) - sum(
                    line._convert_qty(line, pos_line.qty, 'p2s') for pos_line in waiting
                )
        return quantities
