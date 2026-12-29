import re

from markupsafe import Markup

from odoo import _, api, Command, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import formatLang

PURCHASE_RECEIPT_ROLES = ('principal', 'veracruz')
ROUTE_FOLIO_PATTERN = re.compile(r'(?:(.+)/)?(PO|RES|SRO)/(\d+)')


class ResCompanyBranch(models.Model):
    _inherit = 'res.company'

    branch_supply_role = fields.Selection(
        [('principal', 'Principal'), ('veracruz', 'Veracruz')],
        string='Rol de resurtido', copy=False,
        help='Deja el rol vacío para una sucursal solicitante.',
    )
    _branch_supply_role_unique = models.UniqueIndex(
        "(split_part(parent_path, '/', 1), branch_supply_role) WHERE branch_supply_role IS NOT NULL",
        'Esta estructura de empresas ya tiene una sucursal asignada a ese rol de resurtido.',
    )
    branch_supply_center = fields.Boolean(
        string='Recibe compras y surte sucursales', compute='_compute_branch_supply_center',
        store=True,
    )
    branch_requisition_allowed = fields.Boolean(
        string='Puede solicitar resurtido', compute='_compute_branch_requisition_allowed',
    )
    branch_warehouse_id = fields.Many2one(
        'stock.warehouse', string='Almacén de sucursal', check_company=True, copy=False,
        help='Almacén que se propone al solicitar o surtir materiales desde esta sucursal.',
    )
    direct_seller_warehouse_id = fields.Many2one(
        'stock.warehouse', string='Almacén de vendedores directos', copy=False,
        help='Almacén de las nuevas cotizaciones y los resurtidos de vendedores directos de esta compañía.',
    )

    @api.constrains('branch_warehouse_id', 'direct_seller_warehouse_id')
    def _check_branch_warehouse(self):
        for company in self:
            warehouses = company.branch_warehouse_id | company.direct_seller_warehouse_id
            if warehouses.filtered(lambda warehouse: warehouse.company_id != company):
                raise ValidationError(_('El almacén configurado debe pertenecer a esta sucursal.'))

    @api.depends('branch_supply_role')
    def _compute_branch_supply_center(self):
        for company in self:
            company.branch_supply_center = bool(company.branch_supply_role)

    @api.model
    def _migrate_named_branch_supply_roles(self):
        self = self.sudo()
        parameters = self.env['ir.config_parameter']
        key = 'entintados_pdv.branch_supply_roles_migrated'
        if parameters.get_param(key):
            return
        all_companies = self.with_context(active_test=False).search([])
        for companies in all_companies.grouped('root_id').values():
            for role in ('principal', 'veracruz'):
                if companies.filtered(lambda company: company.branch_supply_role == role):
                    continue
                matches = companies.filtered(lambda company: not company.branch_supply_role and
                                             re.search(rf'\b{role}\b', company.name or '', re.IGNORECASE))
                if len(matches) == 1:
                    matches.branch_supply_role = role
        all_companies._compute_branch_supply_center()
        parameters.set_param(key, '1')

    def _compute_branch_requisition_allowed(self):
        for company in self:
            company.branch_requisition_allowed = True


class StockWarehouse(models.Model):
    _inherit = 'stock.warehouse'

    replenishment_transfer_user_ids = fields.Many2many(
        'res.users', 'stock_warehouse_replenishment_transfer_user_rel',
        string='Encargados de traslados', domain=[('share', '=', False), ('active', '=', True)],
    )
    replenishment_purchase_user_ids = fields.Many2many(
        'res.users', 'stock_warehouse_replenishment_purchase_user_rel',
        string='Encargados de compras', domain=[('share', '=', False), ('active', '=', True)],
    )

    def _schedule_replenishment_activities(self, document, user_field, summary):
        self.ensure_one()
        group = ('stock.group_stock_user' if document._name == 'stock.picking'
                 else 'purchase.group_purchase_user')
        eligible = self.sudo()[user_field].filtered(
            lambda user: user.active and not user.share and document.company_id in user.company_ids
            and user.has_group(group)
            and document.with_user(user).with_context(allowed_company_ids=[document.company_id.id]).has_access('read')
        )
        for user in eligible:
            document.sudo().activity_schedule(
                'mail.mail_activity_data_todo', user_id=user.id, summary=summary,
            )

    purchase_receipt_role = fields.Selection(
        [('principal', 'Principal'), ('veracruz', 'Veracruz'), ('disabled', 'Sin recepción de compras')],
        string='Rol para recibir compras',
        help='Selecciona Principal o Veracruz para habilitar este almacén como receptor de compras.',
    )

    branch_requisition_allowed = fields.Boolean(
        string='Permite requisiciones de sucursal', compute='_compute_branch_requisition_allowed',
    )

    branch_supply_center = fields.Boolean(
        string='Recibe compras y surte sucursales',
        compute='_compute_branch_supply_center', store=True,
    )

    def _compute_branch_requisition_allowed(self):
        for warehouse in self:
            warehouse.branch_requisition_allowed = True

    @api.depends('company_id.branch_supply_center', 'purchase_receipt_role')
    def _compute_branch_supply_center(self):
        for warehouse in self:
            warehouse.branch_supply_center = (
                warehouse.purchase_receipt_role in ('principal', 'veracruz')
                if warehouse.purchase_receipt_role else warehouse.company_id.branch_supply_center
            )


class BranchPurchaseRequest(models.Model):
    _name = 'branch.purchase.request'
    _description = 'Solicitud de resurtido entre sucursales'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _check_company_auto = True
    _order = 'id desc'

    name = fields.Char(string='Folio', required=True, readonly=True, copy=False, default='/')
    company_id = fields.Many2one('res.company', string='Sucursal solicitante', required=True,
                                default=lambda self: self.env.company, tracking=True)
    source_company_id = fields.Many2one('res.company', string='Sucursal que surte',
                                       tracking=True)
    root_company_id = fields.Many2one(related='company_id.root_id')
    warehouse_id = fields.Many2one(
        'stock.warehouse', string='Almacén solicitante', required=True, tracking=True, check_company=True,
    )
    partner_id = fields.Many2one('res.partner', string='Proveedor')
    user_id = fields.Many2one('res.users', string='Solicitante', default=lambda self: self.env.user, readonly=True, required=True)
    sale_line_id = fields.Many2one(
        'sale.order.line', string='Línea de venta de origen', readonly=True, copy=False, index=True,
        check_company=True, ondelete='set null',
    )
    sale_order_id = fields.Many2one(
        'sale.order', string='Cotización de origen', readonly=True, copy=False, index=True,
        check_company=True, ondelete='set null',
    )
    pos_order_id = fields.Many2one(
        'pos.order', string='Ticket de origen', readonly=True, copy=False, index=True,
        check_company=True, ondelete='set null',
    )
    is_sale_shortage = fields.Boolean(compute='_compute_is_sale_shortage', store=True)
    line_ids = fields.One2many('branch.purchase.request.line', 'request_id', string='Productos faltantes', copy=True)
    has_line_routes = fields.Boolean(compute='_compute_line_routes')
    has_purchase_lines = fields.Boolean(compute='_compute_line_routes')
    line_routes_complete = fields.Boolean(compute='_compute_line_routes')
    can_generate_line_transfers = fields.Boolean(compute='_compute_line_route_actions')
    has_pending_line_purchase = fields.Boolean(compute='_compute_line_route_actions')
    can_generate_purchase_and_transfers = fields.Boolean(compute='_compute_line_route_actions')
    route_company_ids = fields.Many2many('res.company', compute='_compute_route_companies', compute_sudo=True)
    has_draft_transfers = fields.Boolean(compute='_compute_transfer_documents')
    warehouse_availability = fields.Html(
        string='Disponibilidad por almacén', compute='_compute_warehouse_availability', compute_sudo=False,
    )
    purchase_id = fields.Many2one('purchase.order', string='Solicitud de cotización', readonly=True, copy=False,
                                  ondelete='restrict', tracking=True)
    purchase_state = fields.Selection(related='purchase_id.state', string='Estado de compra')
    purchase_ids = fields.One2many('purchase.order', 'branch_request_id', string='Compras')
    purchase_count = fields.Integer(compute='_compute_purchase_count', groups='purchase.group_purchase_user')
    expected_date = fields.Datetime(string='Fecha prevista', default=fields.Datetime.now, required=True, tracking=True)
    delivery_policy = fields.Selection([
        ('direct', 'Recibir cada producto cuando esté disponible'),
        ('one', 'Recibir todos los productos juntos'),
    ], string='Política de entrega', default='direct', required=True)
    destination_location_id = fields.Many2one(related='warehouse_id.lot_stock_id', string='Ubicación destino')
    source_location_id = fields.Many2one(related='source_warehouse_id.lot_stock_id', string='Ubicación origen')
    # Con sudo: la otra sucursal de la ruta puede no estar activa en la sesión del usuario.
    route_name = fields.Char(string='Ruta', compute='_compute_route_name', compute_sudo=True)
    available_source_company_ids = fields.Many2many('res.company', compute='_compute_supply_route', compute_sudo=True)
    available_destination_company_ids = fields.Many2many('res.company', compute='_compute_supply_route', compute_sudo=True)
    supply_route_issue = fields.Selection([
        ('missing_destination', 'Falta elegir sucursal receptora'),
        ('destination', 'Destino no habilitado'),
        ('unavailable', 'Sin sucursales habilitadas'),
        ('invalid', 'Origen inválido'),
        ('incomplete', 'Ruta incompleta'),
    ], compute='_compute_supply_route', compute_sudo=True)
    cancelled = fields.Boolean(copy=False)
    remainder_closed = fields.Boolean(copy=False, readonly=True, tracking=True)
    closure_reason = fields.Text(string='Motivo de cancelación o cierre', tracking=True, copy=False)
    requisition_ref = fields.Char(string='Requisición de compra', readonly=True, copy=False, tracking=True)
    state = fields.Selection([
        ('draft', 'Borrador'), ('sent', 'Enviado'), ('progress', 'En progreso'),
        ('done', 'Hecho'), ('cancel', 'Cancelado'),
    ], compute='_compute_transfer_progress', string='Estado', store=True, tracking=True)
    picking_ids = fields.Many2many('stock.picking', compute='_compute_transfer_documents')
    picking_count = fields.Integer(compute='_compute_transfer_documents', string='Transferencias')
    can_process_linked_transfers = fields.Boolean(compute='_compute_transfer_documents')
    transfer_responsible_summary = fields.Text(
        compute='_compute_operation_responsible_summary', string='Responsables de traslados',
    )
    purchase_responsible_summary = fields.Text(
        compute='_compute_operation_responsible_summary', string='Responsables de compras',
        groups='purchase.group_purchase_user',
    )

    @api.depends('picking_id.user_id', 'line_ids.move_ids.picking_id.user_id',
                 'purchase_ids.user_id', 'purchase_id.user_id', 'line_ids.route_purchase_id.user_id')
    @api.depends_context('uid', 'company')
    def _compute_operation_responsible_summary(self):
        can_read_purchases = self.env.user.has_group('purchase.group_purchase_user')
        for request in self:
            scoped = request._with_route_companies()
            transfers = scoped.picking_ids
            purchases = scoped._get_linked_purchases() if can_read_purchases else ()
            request.transfer_responsible_summary = '\n'.join(
                '%s · %s' % (picking.name, picking.user_id.name or _('Sin asignar'))
                for picking in transfers
            )
            request.purchase_responsible_summary = '\n'.join(
                '%s · %s' % (purchase.name, purchase.user_id.name or _('Sin asignar'))
                for purchase in purchases
            )

    @api.depends('sale_order_id', 'sale_line_id', 'pos_order_id')
    def _compute_is_sale_shortage(self):
        for request in self:
            request.is_sale_shortage = bool(request.sale_order_id or request.sale_line_id or request.pos_order_id)

    def _get_available_supply_centers(self):
        self.ensure_one()
        return self.env.companies.filtered(lambda company:
            company.root_id == self.company_id.root_id
            and (self.is_sale_shortage or (company.branch_supply_role and company != self.company_id)))

    @api.depends('line_ids.route_method', 'line_ids.route_warehouse_id')
    def _compute_line_routes(self):
        for request in self:
            methods = request.line_ids.mapped('route_method')
            request.has_line_routes = any(methods)
            request.has_purchase_lines = 'purchase' in methods
            request.line_routes_complete = bool(request.line_ids) and all(
                line.route_method and line.route_warehouse_id for line in request.line_ids
            )

    @api.depends('company_id')
    @api.depends_context('uid')
    def _compute_route_companies(self):
        # Se calcula con sudo porque incluye compañías asignadas al usuario que no tiene activas,
        # y Odoo rechaza asignar a un campo registros que el usuario no puede leer.
        for request in self:
            request.route_company_ids = self.env.user.company_ids.filtered(
                lambda company: company.root_id == request.company_id.root_id)

    @api.depends_context('uid', 'company')
    @api.depends('is_sale_shortage', 'company_id.root_id', 'company_id.branch_supply_role', 'warehouse_id.company_id',
                 'source_company_id.root_id', 'source_company_id.branch_supply_role',
                 'source_warehouse_id.company_id')
    def _compute_supply_route(self):
        for request in self:
            centers = request._get_available_supply_centers()
            request.available_source_company_ids = centers
            request.available_destination_company_ids = (
                request.company_id if request.is_sale_shortage else self.env.companies
            )
            source = request.source_company_id
            source_warehouse_company = request.source_warehouse_id.company_id
            invalid_source = source and (
                source.root_id != request.company_id.root_id
                or (not request.is_sale_shortage and (source == request.company_id or not source.branch_supply_role))
            )
            mismatched_warehouse = source_warehouse_company and source_warehouse_company != source
            issue = False
            if not request.company_id:
                issue = 'missing_destination'
            elif invalid_source or mismatched_warehouse:
                issue = 'invalid'
            elif not centers and not request.source_company_id:
                issue = 'unavailable'
            elif not request.source_warehouse_id or request.warehouse_id.company_id != request.company_id:
                issue = 'incomplete'
            request.supply_route_issue = issue

    def action_reselect_supply_origin(self):
        self.ensure_one()
        if self.state != 'draft' or self.purchase_id:
            raise UserError(_('Solo puedes corregir el origen de un borrador sin requisición de compra vinculada.'))
        self.write({'source_company_id': False, 'source_warehouse_id': False})
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name,
            'view_mode': 'form', 'res_id': self.id,
        }

    @api.depends('source_warehouse_id.name', 'warehouse_id.name')
    def _compute_route_name(self):
        for request in self:
            source = request.source_warehouse_id
            destination = request.warehouse_id
            request.route_name = f'{source.name} → {destination.name}' if source and destination and source != destination else False

    def _get_transfer_pickings(self):
        self.ensure_one()
        return self.picking_id | self.line_ids.move_ids.picking_id

    @api.depends('picking_id', 'picking_id.state', 'line_ids.move_ids.picking_id',
                 'line_ids.move_ids.picking_id.state')
    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_transfer_documents(self):
        for request in self:
            domain = [('id', 'in', request.sudo()._get_transfer_pickings().ids)]
            picking_model = request.env['stock.picking']
            can_process = request._can_process_linked_transfers()
            scoped = request._with_route_companies()
            operational = scoped._get_operable_transfer_pickings() if can_process else picking_model
            request.can_process_linked_transfers = can_process and bool(operational.filtered(
                lambda picking: picking.state not in ('done', 'cancel'),
            ))
            if not request.env.user.has_group('stock.group_stock_user') and can_process:
                request.picking_ids = picking_model
                request.picking_count = len(operational)
                request.has_draft_transfers = False
                continue
            if not picking_model.has_access('read'):
                request.picking_ids = picking_model
                request.picking_count = len(operational)
                request.has_draft_transfers = any(picking.state == 'draft' for picking in operational)
                continue
            # Assign only relations readable in the form's current context.
            request.picking_ids = picking_model.search(domain)
            scoped_pickings = request._with_route_companies().env['stock.picking'].search(domain)
            request.picking_count = len(scoped_pickings)
            request.has_draft_transfers = bool(scoped_pickings.filtered(lambda picking: picking.state == 'draft'))

    @api.depends('picking_id', 'picking_id.state', 'line_ids.move_ids.picking_id',
                 'line_ids.move_ids.picking_id.state', 'cancelled', 'line_ids.quantity_pending', 'remainder_closed')
    def _compute_transfer_progress(self):
        for request in self:
            pickings = request._get_transfer_pickings()
            active = pickings.filtered(lambda picking: picking.state != 'cancel')
            if request.cancelled or (pickings and not active):
                request.state = 'cancel'
            elif active and all(picking.state == 'done' for picking in active) and (
                    request.remainder_closed or not any(line.quantity_pending > 0 for line in request.line_ids)):
                request.state = 'done'
            elif active.filtered(lambda picking: picking.state != 'draft'):
                request.state = 'progress'
            else:
                request.state = 'sent' if pickings else 'draft'

    def action_view_transfers(self):
        self.ensure_one()
        self.check_access('read')
        self = self._with_route_companies()
        if self._can_process_linked_transfers() and not self.env.user.has_group('stock.group_stock_user'):
            pickings = self._get_operable_transfer_pickings()
            labels = dict(self.env['stock.picking']._fields['state']._description_selection(self.env))
            return {
                'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': _('Transferencias de %s', self.name), 'sticky': True,
                           'message': '\n'.join(f'{picking.name} · {labels[picking.state]}' for picking in pickings)},
            }
        return {
            'type': 'ir.actions.act_window', 'name': _('Transferencias'),
            'res_model': 'stock.picking', 'view_mode': 'list,form',
            'domain': [('id', 'in', self.picking_ids.ids)],
            'context': dict(self.env.context),
        }

    def _can_process_linked_transfers(self):
        user = self.env.user
        return user.has_group('purchase.group_purchase_user') or user.has_group('sales_team.group_sale_salesman')

    def _get_operable_transfer_pickings(self):
        self.ensure_one()
        companies = self.env.user.company_ids & self.route_company_ids
        return self.sudo()._get_transfer_pickings().filtered(lambda picking:
            picking.company_id in companies
            and (picking.picking_type_code == 'internal' or picking.branch_direction == 'outbound')
            and picking.move_ids
            and all(move.branch_request_line_id.request_id.id == self.id for move in picking.move_ids)
        )

    def _get_transfer_operator_request(self):
        self.ensure_one()
        self.check_access('read')
        if not self._can_process_linked_transfers() or self.company_id not in self.env.user.company_ids:
            raise UserError(_('No tienes permiso para operar los traslados de esta solicitud.'))
        self.env['res.company']._with_locked_records(self)
        return self._with_route_companies()

    def action_generate_linked_transfers(self):
        request = self._get_transfer_operator_request()
        if not request.has_line_routes:
            raise UserError(_('Completa la ruta de cada línea antes de generar los traslados.'))
        request.sudo()._create_transfers_by_line()
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def action_validate_linked_transfers(self):
        request = self._get_transfer_operator_request()
        pickings = request._get_operable_transfer_pickings().filtered(
            lambda picking: picking.state not in ('done', 'cancel'),
        )
        if not pickings:
            raise UserError(_('Esta solicitud no tiene traslados pendientes.'))
        for picking in pickings.sorted('id'):
            if picking.state == 'draft':
                picking.action_confirm()
            picking.action_assign()
            moves = picking.move_ids.filtered(lambda move: move.state != 'cancel')
            if any(move.product_uom.compare(move.quantity, move.product_uom_qty) != 0 for move in moves):
                raise UserError(_('El traslado %s requiere completar las cantidades antes de validar.', picking.name))
            moves.picked = True
            picking.with_context(skip_backorder=True, skip_sms=True).button_validate()
            if picking.state != 'done':
                raise UserError(_('El traslado %s requiere completar los datos de la operación.', picking.name))
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def _get_linked_purchases(self):
        self.ensure_one()
        self = self._with_route_companies()
        linked = self.purchase_ids | self.purchase_id | self.line_ids.route_purchase_id
        return self.env['purchase.order'].search([('id', 'in', linked.ids)])

    def _with_route_companies(self):
        return self.with_context(allowed_company_ids=(self.env.companies | self.route_company_ids).ids)

    def action_view_origin_sale(self):
        self.ensure_one()
        self.check_access('read')
        sale = self.sale_order_id or self.sale_line_id.order_id
        sale.check_access('read')
        return sale.get_formview_action()

    def action_view_origin_pos(self):
        self.ensure_one()
        self.check_access('read')
        self.pos_order_id.check_access('read')
        return self.pos_order_id.get_formview_action()

    @api.depends('purchase_ids', 'purchase_id', 'line_ids.route_purchase_id')
    @api.depends_context('uid', 'company')
    def _compute_purchase_count(self):
        for request in self:
            request.purchase_count = len(request._get_linked_purchases())

    def action_view_linked_purchases(self):
        purchases = self._get_linked_purchases()
        if len(purchases) == 1:
            return dict(purchases.get_formview_action(), context=dict(purchases.env.context))
        return {
            'type': 'ir.actions.act_window', 'name': _('Compras del resurtido'),
            'res_model': 'purchase.order', 'view_mode': 'list,form',
            'domain': [('id', 'in', purchases.ids)],
            'context': dict(self._with_route_companies().env.context),
        }

    @api.depends('company_id', 'line_ids.product_id', 'line_ids.quantity_pending')
    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_warehouse_availability(self):
        for request in self:
            request.warehouse_availability = False
            products = request.line_ids.product_id.filtered('is_storable')
            if not request.company_id or not products:
                continue
            companies = self.env.user.company_ids
            warehouses = self.env['stock.warehouse'].with_context(allowed_company_ids=companies.ids).search(
                [('company_id', 'in', companies.ids)], order='company_id, name, id',
            )
            if not warehouses:
                continue
            available = {
                warehouse: {
                    product.id: product.free_qty
                    for product in products.with_company(warehouse.company_id).with_context(warehouse_id=warehouse.id)
                }
                for warehouse in warehouses
            }
            headers = Markup('').join(
                Markup('<th scope="col" class="text-start">{}<small class="d-block text-muted fw-normal">{}</small></th>').format(
                    warehouse.name, warehouse.company_id.name,
                )
                for warehouse in warehouses
            )
            rows = []
            for product in products:
                pending = sum(request.line_ids.filtered(lambda line: line.product_id == product).mapped('quantity_pending'))
                cells = []
                for warehouse in warehouses:
                    quantity = available[warehouse][product.id]
                    insufficient = product.uom_id.compare(quantity, pending) < 0
                    status = 'text-danger' if insufficient else ''
                    if not quantity:
                        status = 'text-muted'
                    cells.append(Markup('<td class="text-end {}">{}</td>').format(
                        status, formatLang(self.env, quantity, dp='Product Unit'),
                    ))
                rows.append(Markup('<tr><th scope="row">{}<br/><small class="text-muted">{}</small></th>{}</tr>').format(
                    product.display_name, product.uom_id.name, Markup('').join(cells),
                ))
            request.warehouse_availability = Markup(
                '<table class="table table-striped align-middle mb-0">'
                '<thead><tr><th scope="col">{}</th>{}</tr></thead><tbody>{}</tbody></table>'
            ).format(_('Producto'), headers, Markup('').join(rows))

    def action_print_request(self):
        return self.env.ref('entintados_pdv.action_report_branch_resurtido').report_action(self)

    def action_print_requisition(self):
        if any(not request.requisition_ref for request in self):
            raise UserError(_('Prepara la requisición de compra antes de imprimirla.'))
        return self.env.ref('entintados_pdv.action_report_branch_requisition').report_action(self)

    def action_send_request(self):
        self.ensure_one()
        self.action_create_transfer()
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name,
            'view_mode': 'form', 'res_id': self.id,
        }

    def action_start_transfer(self):
        self.ensure_one()
        self.check_access('write')
        self.env['res.company']._with_locked_records(self)
        if not self.env.su and not self.env.user.has_group('stock.group_stock_user'):
            raise UserError(_('Solo el personal de almacén puede confirmar el resurtido.'))
        self._with_route_companies().picking_ids.filtered(lambda picking: picking.state == 'draft').action_confirm()
        return self.action_view_transfers()

    def action_cancel_request(self):
        self.ensure_one()
        self.check_access('write')
        self = self._with_route_companies()
        self.env['res.company']._with_locked_records(self)
        if not self.closure_reason:
            raise UserError(_('Indica el motivo de cancelación en la pestaña Compra y cierre.'))
        if self.picking_ids.filtered(lambda picking: picking.state == 'done'):
            raise UserError(_('Registra una devolución para los materiales que ya se trasladaron.'))
        self.picking_ids.filtered(lambda picking: picking.state != 'cancel').action_cancel()
        super().write({'cancelled': True})
        self.message_post(body=_('Solicitud cancelada por %(user)s. Motivo: %(reason)s',
                                user=self.env.user.name, reason=self.closure_reason))

    def action_close_remainder(self):
        self.ensure_one()
        self.check_access('write')
        self = self._with_route_companies()
        self.env['res.company']._with_locked_records(self)
        (self.source_company_id or self.company_id)._check_stock_control_department()
        if self.state != 'progress' or not self.closure_reason:
            raise UserError(_('Indica el motivo para cerrar el remanente de una solicitud en progreso.'))
        self.picking_ids.filtered(lambda picking: picking.state not in ('done', 'cancel')).action_cancel()
        super().write({'remainder_closed': True})
        self.message_post(body=_('Remanente cerrado por %(user)s. Motivo: %(reason)s',
                                user=self.env.user.name, reason=self.closure_reason))

    def write(self, vals):
        if {'remainder_closed', 'cancelled'} & vals.keys():
            raise UserError(_('Utiliza Cerrar remanente para autorizar el cierre parcial.'))
        if {'warehouse_id', 'source_warehouse_id', 'company_id', 'source_company_id', 'line_ids',
                'expected_date', 'delivery_policy'} & vals.keys():
            self.env['res.company']._with_locked_records(self)
            self.invalidate_recordset(['picking_id', 'cancelled'])
            if any(request.picking_id or request.cancelled for request in self) and not (
                vals.keys() == {'line_ids'}
                and all(
                    command[0] == Command.UPDATE and command[1] in self.line_ids.ids
                    and command[2].keys() == {'purchase_vendor_id'}
                    for command in vals['line_ids']
                )
            ):
                raise UserError(_('Los datos de una solicitud enviada o cancelada ya no se pueden modificar.'))
        result = super().write(vals)
        if 'line_ids' in vals:
            self._update_route_folio()
        return result

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals['cancelled'] = False
            vals['remainder_closed'] = False
            if not vals.get('name') or vals['name'] == '/':
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['name'] = self.env['ir.sequence'].with_company(company).next_by_code('branch.purchase.request')
        requests = super().create(vals_list)
        requests._update_route_folio()
        return requests

    @api.model
    def _initialize_route_sequences(self):
        for code in ('PO', 'RES', 'SRO'):
            sequence = self.env.ref(f'entintados_pdv.sequence_branch_route_{code.lower()}')
            if code == 'SRO' and sequence.padding != 3:
                sequence.padding = 3
            folios = self.sudo().search([
                '|', ('name', '=like', f'%/{code}/%'), ('name', '=like', f'{code}/%'),
            ]).mapped('name')
            used_numbers = (
                int(match[3]) for folio in folios
                if (match := ROUTE_FOLIO_PATTERN.fullmatch(folio)) and match[2] == code
                and (code != 'SRO' or match[1] or len(match[3]) != 5 or not match[3].startswith('0'))
            )
            next_number = max(used_numbers, default=0) + 1
            if sequence.number_next_actual < next_number:
                sequence.number_next_actual = next_number

    def _update_route_folio(self):
        operation_codes = {
            frozenset({'purchase'}): 'PO',
            frozenset({'transfer'}): 'RES',
            frozenset({'purchase', 'transfer'}): 'SRO',
        }
        for request in self:
            if request.state != 'draft' or request.purchase_id or request.picking_ids:
                continue
            current = ROUTE_FOLIO_PATTERN.fullmatch(request.name or '')
            if not current:
                continue
            code = operation_codes.get(frozenset(request.line_ids.mapped('route_method')))
            if code and all(line.route_warehouse_id for line in request.line_ids):
                legacy_draft = not current[1] and current[2] == 'SRO' and len(current[3]) == 5 and current[3].startswith('0')
                if current[2] == code and not legacy_draft:
                    number = f'{int(current[3]):0{3 if code == "SRO" else 4}d}'
                else:
                    sequence = self.env.ref(f'entintados_pdv.sequence_branch_route_{code.lower()}')
                    number = sequence.next_by_id()
                folio = f'{code}/{number}'
            elif current[1] or current[2] in ('PO', 'RES') or (current[2] == 'SRO' and len(current[3]) != 5):
                folio = self.env['ir.sequence'].with_company(request.company_id).next_by_code('branch.purchase.request')
            else:
                continue
            if request.name != folio:
                super(BranchPurchaseRequest, request).write({'name': folio})

    source_warehouse_id = fields.Many2one(
        'stock.warehouse', string='Almacén que surte', tracking=True,
    )
    picking_id = fields.Many2one(
        'stock.picking', string='Movimiento entre sucursales', readonly=True, copy=False,
        ondelete='restrict', tracking=True,
    )
    picking_state = fields.Selection(related='picking_id.state', string='Estado del movimiento')

    @api.constrains('company_id', 'warehouse_id', 'source_company_id', 'source_warehouse_id', 'sale_line_id',
                    'sale_order_id', 'pos_order_id')
    def _check_transfer_warehouses(self):
        for request in self:
            if request.warehouse_id.company_id != request.company_id:
                raise ValidationError(_('La sucursal solicitante debe pertenecer a la empresa de la requisición.'))
            if request.source_company_id and (
                request.source_company_id.root_id != request.company_id.root_id
                or (not request.is_sale_shortage and request.source_company_id == request.company_id)
            ):
                raise ValidationError(_('La sucursal que surte debe ser distinta del destino y pertenecer al mismo grupo de empresas.'))
            if not request.is_sale_shortage and request.source_company_id and not request.source_company_id.branch_supply_role:
                raise ValidationError(_('Configura la sucursal que surte como Principal o Veracruz en Inventario → Configuración → Sucursales de resurtido.'))
            if request.source_warehouse_id:
                if not request.is_sale_shortage and not request.source_warehouse_id.branch_supply_center:
                    raise ValidationError(_('La sucursal que surte debe ser Principal o Veracruz.'))
                if request.source_warehouse_id.company_id != request.source_company_id:
                    raise ValidationError(_('El almacén que surte debe pertenecer a la sucursal de origen.'))
                if request.source_warehouse_id == request.warehouse_id:
                    raise ValidationError(_('Selecciona dos sucursales distintas.'))

    def action_create_transfer(self):
        self.ensure_one()
        self.check_access('write')
        self.env['res.company']._with_locked_records(self)
        self.invalidate_recordset(['picking_id'])
        self._update_route_folio()
        if self.has_line_routes:
            return self._create_transfers_by_line()
        if not self.picking_id:
            if self.cancelled:
                raise UserError(_('Esta solicitud está cancelada.'))
            self._check_transfer_warehouses()
            if not self.source_warehouse_id:
                raise UserError(_('Selecciona la sucursal y el almacén que surten antes de enviar.'))
            if not self.line_ids:
                raise UserError(_('Agrega al menos un producto antes de enviar.'))
            if len(self.line_ids.product_id) != len(self.line_ids):
                raise UserError(_('Reúne las cantidades del mismo producto en una sola línea antes de enviar.'))
            if self.line_ids.filtered(lambda line: line.product_id.type != 'consu'):
                raise UserError(_('Las solicitudes de resurtido requieren productos físicos.'))
            if self.is_sale_shortage and any(
                line.product_uom_id.compare(line.source_free_qty, line.quantity_pending) < 0
                for line in self.line_ids
            ):
                raise UserError(_('El almacén de origen no cubre el faltante. Elige otro almacén o prepara la compra.'))
            self.picking_id = self._create_routed_picking(self.source_warehouse_id, self.line_ids, pending=False)
        return {
            'type': 'ir.actions.act_window', 'res_model': 'stock.picking',
            'view_mode': 'form', 'res_id': self.picking_id.id,
        }

    def _create_transfers_by_line(self):
        self = self._with_route_companies()
        if self.cancelled or self.remainder_closed:
            raise UserError(_('La solicitud está cerrada.'))
        self._check_line_routes()
        ready = self._get_ready_transfer_lines()
        if not ready:
            raise UserError(_(
                'Ninguna línea puede surtirse desde el origen elegido. Si ningún almacén tiene existencias, '
                'cambia la operación a Compra. Si ya hay una compra vinculada, valida primero su recepción.'
            ))
        self._create_pickings_for_lines(ready)
        return self.action_view_transfers()

    def _create_pickings_for_lines(self, lines, purchase_receipt=None):
        for (warehouse, destination), warehouse_lines in lines.grouped(
            lambda line: (line.route_warehouse_id, line._get_route_destination())
        ).items():
            picking = self._create_routed_picking(
                warehouse, warehouse_lines, destination=destination, purchase_receipt=purchase_receipt,
            )
            if not self.picking_id:
                self.picking_id = picking

    @api.depends('line_ids.route_method', 'line_ids.route_warehouse_id', 'line_ids.route_destination_warehouse_id',
                 'warehouse_id', 'line_ids.quantity_pending',
                 'line_ids.move_ids.state', 'line_ids.source_free_qty', 'line_ids.route_purchase_id.state',
                 'line_ids.route_purchase_id.order_line.qty_received')
    @api.depends_context('uid')
    def _compute_line_route_actions(self):
        for request in self:
            request.can_generate_line_transfers = bool(request.has_line_routes and request._get_ready_transfer_lines())
            request.has_pending_line_purchase = any(
                line.route_method == 'purchase' and line.quantity_pending > 0
                and line.route_purchase_id.sudo().state in (False, 'cancel')
                for line in request.line_ids
            )
            request.can_generate_purchase_and_transfers = (
                request.can_generate_line_transfers and request.has_pending_line_purchase
                and request.line_routes_complete and self.env.user.has_group('purchase.group_purchase_user')
            )

    def _get_ready_transfer_lines(self, lines=None):
        lines = self.line_ids if lines is None else lines
        pending = lines.filtered(lambda line: line.quantity_pending > 0 and not line.move_ids.filtered(
            lambda move: move.state not in ('done', 'cancel')))
        ready = self.env['branch.purchase.request.line']
        allocated = {}
        for line in pending:
            if not line.route_warehouse_id or line.route_warehouse_id == line._get_route_destination():
                continue
            key = (line.product_id, line.route_warehouse_id)
            free_qty = line.product_id.uom_id._compute_quantity(
                line.source_free_qty - allocated.get(key, 0.0), line.product_uom_id, round=False,
            )
            if line.product_uom_id.compare(free_qty, line.quantity_pending) < 0:
                continue
            purchase = line.route_purchase_id.sudo()
            has_receipt = line.route_method == 'purchase' and purchase.state in ('purchase', 'done') and any(
                item.product_id.id == line.product_id.id and item.qty_received > 0 for item in purchase.order_line
            )
            if line.route_method == 'transfer' or has_receipt:
                ready |= line
                allocated[key] = allocated.get(key, 0.0) + line.product_uom_id._compute_quantity(
                    line.quantity_pending, line.product_id.uom_id, round=False,
                )
        return ready

    def _check_line_routes(self):
        if not self.warehouse_id or self.warehouse_id.company_id != self.company_id:
            raise UserError(_('Selecciona el almacén de destino de la solicitud.'))
        if any(not line.route_method or not line.route_warehouse_id for line in self.line_ids):
            raise UserError(_('Completa el tipo de ruta y el almacén en cada línea.'))
        self.line_ids._check_route_warehouse()
        route_keys = {
            (line.product_id.id, line.route_warehouse_id.id, line.route_method,
             line._get_route_destination().id)
            for line in self.line_ids
        }
        if len(route_keys) != len(self.line_ids):
            raise UserError(_('Reúne las cantidades del mismo producto en una sola línea por operación, origen y destino.'))
        if self.line_ids.filtered(lambda line: line.product_id.type != 'consu'):
            raise UserError(_('Las solicitudes de resurtido requieren productos físicos.'))

    def _create_routed_picking(self, warehouse, lines, *, pending=True, purchase_receipt=None, destination=None):
        source_company = warehouse.company_id
        source = warehouse.with_company(source_company)
        destination = destination or self.warehouse_id
        destination_company = destination.company_id
        destination = destination.with_company(destination_company)
        cross_company = source_company != destination_company
        picking_type = source.out_type_id if cross_company else source.int_type_id
        if not picking_type:
            raise UserError(_('Pide a tu administrador que configure la operación de salida del almacén que envía.'))
        if cross_company and not destination.in_type_id:
            raise UserError(_('Pide a tu administrador que configure la operación de recepción del almacén que recibe.'))
        destination_location = self.env.ref('stock.stock_location_customers') if cross_company else destination.lot_stock_id
        picking = self.env['stock.picking'].with_company(source_company).create({
            'company_id': source_company.id,
            'picking_type_id': picking_type.id,
            'branch_purchase_receipt_id': purchase_receipt.id if purchase_receipt else False,
            'branch_direction': 'outbound' if cross_company else False,
            'partner_id': destination_company.partner_id.id if cross_company else False,
            'location_id': source.lot_stock_id.id,
            'location_dest_id': destination_location.id,
            'origin': self.name,
            'scheduled_date': self.expected_date,
            'move_type': self.delivery_policy,
            'move_ids': [Command.create({
                'branch_request_line_id': line.id,
                'product_id': line.product_id.id,
                'product_uom_qty': line.quantity_pending if pending else line.quantity,
                'product_uom': line.product_uom_id.id,
                'location_id': source.lot_stock_id.id,
                'location_dest_id': destination_location.id,
                'company_id': source_company.id,
            }) for line in lines],
        })

        source._schedule_replenishment_activities(
            picking, 'replenishment_transfer_user_ids', _('Validar traslado de resurtido'),
        )
        return picking

    def action_generate_purchase_and_transfers(self):
        self.ensure_one()
        if not self.env.user.has_group('purchase.group_purchase_user'):
            raise UserError(_('Necesitas permisos de Compras para generar ambas operaciones.'))
        self.check_access('write')
        self.env['res.company']._with_locked_records(self)
        self.invalidate_recordset()
        request = self._with_route_companies()
        if not request.has_pending_line_purchase or not request.can_generate_line_transfers:
            raise UserError(_('Actualiza la solicitud y revisa las compras y los traslados pendientes.'))
        request.action_create_purchase()
        if self.env.user.has_group('stock.group_stock_user'):
            request.action_create_transfer()
        else:
            request.action_generate_linked_transfers()
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    def action_create_purchase(self):
        self.ensure_one()
        self.check_access('write')
        self.env['res.company']._with_locked_records(self)
        self.invalidate_recordset(['purchase_id'])
        self._update_route_folio()
        if self.has_line_routes:
            return self._create_purchases_by_line()
        if not self.purchase_id:
            if self.cancelled or self.remainder_closed:
                raise UserError(_('La solicitud está cerrada.'))
            self._check_transfer_warehouses()
            if not self.source_warehouse_id:
                raise UserError(_('Selecciona la sucursal y el almacén que surten antes de preparar la compra.'))
            if self.source_warehouse_id.purchase_receipt_role not in PURCHASE_RECEIPT_ROLES:
                raise UserError(_('La recepción de compras requiere un almacén de Principal o Veracruz.'))
            if not self.partner_id:
                raise UserError(_('Selecciona el proveedor en la pestaña Compra y cierre.'))
            if not self.source_warehouse_id.in_type_id:
                raise UserError(_('Pide a tu administrador que configure la recepción de compras del almacén que envía.'))
            if len(self.line_ids.product_id) != len(self.line_ids):
                raise UserError(_('Reúne las cantidades del mismo producto en una sola línea antes de preparar la requisición.'))
            commands = []
            for line in self.line_ids:
                own_reserved = sum(
                    move.product_uom._compute_quantity(move.quantity, line.product_uom_id)
                    for move in line.move_ids if move.state in ('assigned', 'partially_available')
                )
                shortage = max(line.quantity_pending - max(line.source_free_qty + own_reserved, 0), 0)
                if line.product_uom_id.compare(shortage, 0) > 0:
                    commands.append(Command.create({
                        'product_id': line.product_id.id, 'product_qty': shortage,
                        'product_uom_id': line.product_uom_id.id,
                    }))
            if not commands:
                raise UserError(_('Los productos solicitados tienen disponibilidad suficiente en la sucursal que surte.'))
            reference = self.env['ir.sequence'].with_company(self.source_company_id).next_by_code('branch.purchase.requisition')
            self.purchase_id = self.env['purchase.order'].with_company(self.source_company_id).create({
                'company_id': self.source_company_id.id, 'partner_id': self.partner_id.id,
                'picking_type_id': self.source_warehouse_id.in_type_id.id,
                'origin': '%s / %s' % (reference, self.name),
                'branch_request_id': self.id, 'order_line': commands,
            })
            self.requisition_ref = reference
            self.source_warehouse_id._schedule_replenishment_activities(
                self.purchase_id, 'replenishment_purchase_user_ids', _('Revisar compra de resurtido'),
            )
            self.message_post(body=_('Requisición %(reference)s vinculada a %(purchase)s.',
                                    reference=reference, purchase=self.purchase_id.name))
        return {
            'type': 'ir.actions.act_window', 'res_model': 'purchase.order',
            'view_mode': 'form', 'res_id': self.purchase_id.id,
        }

    def _create_purchases_by_line(self):
        self = self._with_route_companies()
        if self.cancelled or self.remainder_closed:
            raise UserError(_('La solicitud está cerrada.'))
        self._check_line_routes()
        purchase_lines = self.line_ids.filtered(lambda line: line.route_method == 'purchase'
                                                and (not line.route_purchase_id or line.route_purchase_id.state == 'cancel')
                                                and line.quantity_pending > 0)
        purchase_date = fields.Datetime.now()
        missing = purchase_lines.filtered(lambda line: not line.purchase_vendor_id)
        if missing:
            raise UserError(_('Selecciona un proveedor de compra para los siguientes productos:\n%s',
                              '\n'.join(missing.product_id.mapped('display_name'))))

        groups = {}
        for line in purchase_lines:
            if not line.purchase_vendor_id.is_supplier:
                raise UserError(_('El contacto %s debe estar marcado como Proveedor.',
                                  line.purchase_vendor_id.display_name))
            key = line.route_warehouse_id, line.purchase_vendor_id, line._get_route_destination()
            groups[key] = groups.get(key, self.env['branch.purchase.request.line']) | line

        for (warehouse, vendor, _destination), lines in groups.items():
            company = warehouse.company_id
            if not warehouse.in_type_id:
                raise UserError(_('Configura la recepción de compras de %s.', warehouse.display_name))
            reference = self.env['ir.sequence'].with_company(company).next_by_code('branch.purchase.requisition')
            purchase = self.env['purchase.order'].with_company(company).create({
                'company_id': company.id, 'partner_id': vendor.id, 'date_order': purchase_date,
                'picking_type_id': warehouse.in_type_id.id,
                'origin': '%s / %s' % (reference, self.name),
                'branch_request_id': self.id,
                'order_line': [Command.create({
                    'product_id': line.product_id.id, 'product_qty': line.quantity_pending,
                    'product_uom_id': line.product_uom_id.id,
                }) for line in lines],
            })
            lines.route_purchase_id = purchase
            warehouse._schedule_replenishment_activities(
                purchase, 'replenishment_purchase_user_ids', _('Revisar compra de resurtido'),
            )
            if not self.purchase_id:
                self.write({'purchase_id': purchase.id, 'requisition_ref': reference})
            self.message_post(body=_('Requisición %(reference)s vinculada a %(purchase)s.',
                                     reference=reference, purchase=purchase.name))
        purchases = self.line_ids.route_purchase_id
        if not purchases:
            raise UserError(_('Marca al menos un producto con ruta de Compra.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Compras del resurtido'),
            'res_model': 'purchase.order', 'view_mode': 'list,form', 'domain': [('id', 'in', purchases.ids)],
            'context': dict(self.env.context, allowed_company_ids=(self.env.companies | self.route_company_ids).ids),
        }

    @api.onchange('company_id')
    def _onchange_default_supply_center(self):
        centers = self._get_available_supply_centers()
        if self.source_company_id not in centers:
            self.source_company_id = centers.sorted(lambda company: company.branch_supply_role != 'principal')[:1]
        self._onchange_source_company()
        if self.company_id and self.warehouse_id.company_id != self.company_id:
            self.warehouse_id = self.company_id.branch_warehouse_id or (
                self.env['stock.warehouse'].with_company(self.company_id).search([
                    ('company_id', '=', self.company_id.id),
                ], limit=1))

    @api.onchange('source_company_id')
    def _onchange_source_company(self):
        if not self.source_company_id:
            self.source_warehouse_id = False
        elif self.source_warehouse_id.company_id != self.source_company_id:
            self.source_warehouse_id = self.source_company_id.branch_warehouse_id or (
                self.env['stock.warehouse'].with_company(self.source_company_id).search([
                    ('company_id', '=', self.source_company_id.id),
                ], limit=1))


class BranchPurchaseRequestLine(models.Model):
    _name = 'branch.purchase.request.line'
    _description = 'Producto faltante de una solicitud de resurtido'
    _check_company_auto = True

    request_id = fields.Many2one('branch.purchase.request', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='request_id.company_id', store=True)
    product_id = fields.Many2one('product.product', string='Producto', required=True, check_company=True)
    quantity = fields.Float(string='Cantidad', required=True, default=1, digits='Product Unit')
    product_uom_id = fields.Many2one(related='product_id.uom_id', string='Unidad de medida')
    route_method = fields.Selection([('transfer', 'Traslado'), ('purchase', 'Compra')], string='Operación')
    route_warehouse_id = fields.Many2one('stock.warehouse', string='Almacén de origen o recepción')
    route_destination_warehouse_id = fields.Many2one('stock.warehouse', string='Almacén destino final')
    route_destination_name = fields.Char(string='Nombre del almacén destino', compute='_compute_line_route_name')
    route_purchase_id = fields.Many2one('purchase.order', string='Orden de compra', readonly=True, copy=False)
    route_purchase_state = fields.Selection(related='route_purchase_id.state')
    purchase_vendor_id = fields.Many2one('res.partner', string='Proveedor de compra', domain=[('is_supplier', '=', True)])
    route_vendor_id = fields.Many2one(related='route_purchase_id.partner_id', string='Proveedor de la orden')
    # The route domain only needs IDs. A relational field rechecks warehouse access
    # in the form's active-company context when Odoo caches its computed value.
    eligible_transfer_warehouse_ids = fields.Json(compute='_compute_eligible_transfer_warehouses')
    can_select_transfer = fields.Boolean(compute='_compute_eligible_transfer_warehouses')
    route_name = fields.Char(compute='_compute_line_route_name', string='Ruta')
    move_ids = fields.One2many('stock.move', 'branch_request_line_id')
    quantity_progress = fields.Float(string='Cantidad en progreso', compute='_compute_quantities', digits='Product Unit')
    quantity_reserved = fields.Float(string='Cantidad reservada', compute='_compute_quantities', digits='Product Unit')
    quantity_done = fields.Float(string='Cantidad finalizada', compute='_compute_quantities', digits='Product Unit')
    quantity_pending = fields.Float(string='Cantidad pendiente', compute='_compute_quantity_pending',
                                    digits='Product Unit', store=True)
    source_physical_qty = fields.Float(string='Existencia física origen', compute='_compute_source_stock', digits='Product Unit')
    source_free_qty = fields.Float(string='Disponible origen', compute='_compute_source_stock', digits='Product Unit')
    source_reserved_qty = fields.Float(string='Reservado origen', compute='_compute_source_stock', digits='Product Unit')
    source_forecast_qty = fields.Float(string='Previsto origen', compute='_compute_source_stock', digits='Product Unit')
    state = fields.Selection(related='request_id.state', string='Estado')

    def _get_done_quantity(self):
        self.ensure_one()
        return sum(
            move.product_uom._compute_quantity(move.quantity, self.product_uom_id)
            for move in self.move_ids if move.state == 'done' and move.picking_id.branch_direction != 'outbound'
        )

    @api.depends('move_ids.state', 'move_ids.quantity', 'move_ids.product_uom_qty',
                 'move_ids.product_uom', 'product_uom_id', 'quantity', 'move_ids.picking_id.branch_direction')
    def _compute_quantities(self):
        for line in self:
            line.quantity_progress = sum(
                move.product_uom._compute_quantity(move.product_uom_qty, line.product_uom_id)
                for move in line.move_ids if move.state not in ('done', 'cancel')
            )
            line.quantity_done = line._get_done_quantity()
            line.quantity_reserved = sum(
                move.product_uom._compute_quantity(move.quantity, line.product_uom_id)
                for move in line.move_ids if move.state in ('assigned', 'partially_available')
            )

    @api.depends('move_ids.state', 'move_ids.quantity', 'move_ids.product_uom',
                 'product_uom_id', 'quantity', 'move_ids.picking_id.branch_direction')
    def _compute_quantity_pending(self):
        for line in self:
            line.quantity_pending = max(line.quantity - line._get_done_quantity(), 0)

    def _get_route_destination(self):
        self.ensure_one()
        return self.route_destination_warehouse_id or self.request_id.warehouse_id

    def action_open_replenishment_request(self):
        self.ensure_one()
        self.check_access('read')
        request = self.request_id
        request.check_access('read')
        return request.get_formview_action()

    @api.depends('route_method', 'route_warehouse_id.name', 'route_destination_warehouse_id.name',
                 'request_id.warehouse_id.name', 'request_id.route_name')
    def _compute_line_route_name(self):
        for line in self:
            request = line.request_id._with_route_companies()
            destination = line._get_route_destination().with_env(request.env)
            line.route_destination_name = destination.name
            if line.route_warehouse_id and destination:
                source = line.route_warehouse_id.with_env(request.env)
                route = f'{source.name} → {destination.name}'
                if line.route_method == 'purchase':
                    line.route_name = _('Compra → %s', source.name if source == destination else route)
                else:
                    line.route_name = route
            else:
                line.route_name = line.request_id.route_name if not line.route_method else False

    @api.constrains('route_warehouse_id', 'route_destination_warehouse_id', 'route_method', 'request_id')
    def _check_route_warehouse(self):
        for line in self:
            request = line.request_id._with_route_companies()
            destination = line._get_route_destination().with_env(request.env)
            if line.route_destination_warehouse_id and (
                destination.company_id not in request.route_company_ids
                or (request.is_sale_shortage and destination != request.warehouse_id)
            ):
                raise ValidationError(_('Selecciona un destino permitido para esta solicitud.'))
            source = line.route_warehouse_id.with_env(request.env)
            if not source:
                continue
            if source.company_id not in request.route_company_ids:
                raise ValidationError(_('Elige un almacén activo del mismo grupo.'))
            if source == destination and line.route_method != 'purchase':
                raise ValidationError(_('Elige un almacén activo del mismo grupo, distinto al destino.'))
            if line.route_method == 'purchase' and source.purchase_receipt_role not in PURCHASE_RECEIPT_ROLES:
                raise ValidationError(_('La ruta de Compra requiere un almacén receptor de Principal o Veracruz.'))

    @api.depends('product_id', 'quantity_pending', 'request_id.warehouse_id', 'route_destination_warehouse_id',
                 'request_id.route_company_ids')
    @api.depends_context('allowed_company_ids')
    def _compute_eligible_transfer_warehouses(self):
        Warehouse = self.env['stock.warehouse']
        for line in self:
            line.eligible_transfer_warehouse_ids = []
            line.can_select_transfer = False
            if not line.product_id or not line.quantity_pending:
                continue
            companies = line.request_id.route_company_ids
            warehouses = Warehouse.with_context(allowed_company_ids=companies.ids).search([
                ('company_id', 'in', companies.ids),
                ('id', '!=', line._get_route_destination().id),
            ])
            eligible = warehouses.filtered(lambda warehouse:
                line.product_uom_id.compare(
                    line.product_id.uom_id._compute_quantity(
                        line.product_id.with_company(warehouse.company_id).with_context(warehouse_id=warehouse.id).free_qty,
                        line.product_uom_id, round=False,
                    ),
                    line.quantity_pending,
                ) >= 0
            )
            line.eligible_transfer_warehouse_ids = eligible.ids
            line.can_select_transfer = bool(eligible)

    @api.onchange('route_method', 'product_id', 'quantity', 'route_destination_warehouse_id')
    def _onchange_transfer_availability(self):
        if self.route_method == 'transfer' and self.product_id and self.quantity_pending:
            if self.route_warehouse_id.id not in self.eligible_transfer_warehouse_ids:
                self.route_warehouse_id = False
            if not self.eligible_transfer_warehouse_ids:
                self.route_method = False
                return {'warning': {
                    'title': _('Sin existencias suficientes'),
                    'message': _('Ningún almacén puede surtir esta línea. Selecciona la operación Compra.'),
                }}

    @api.depends('product_id', 'product_id.qty_available', 'product_id.free_qty',
                 'product_id.virtual_available', 'request_id.source_warehouse_id', 'product_uom_id',
                 'request_id.source_company_id', 'route_warehouse_id')
    def _compute_source_stock(self):
        for line in self:
            request = line.request_id._with_route_companies()
            warehouse = line.route_warehouse_id.with_env(request.env) or request.source_warehouse_id
            product = line.product_id.with_company(warehouse.company_id or self.env.company).with_context(
                warehouse_id=warehouse.id)
            valid = bool(product and line.product_uom_id and warehouse)
            line.source_physical_qty = product.qty_available if valid else 0
            line.source_free_qty = product.free_qty if valid else 0
            line.source_reserved_qty = max(line.source_physical_qty - line.source_free_qty, 0)
            line.source_forecast_qty = product.virtual_available if valid else 0

    @api.model_create_multi
    def create(self, vals_list):
        requests = self.env['branch.purchase.request'].browse(
            [vals['request_id'] for vals in vals_list if vals.get('request_id')]
        )
        if any(request.picking_id or request.cancelled for request in requests):
            raise UserError(_('Agrega productos antes de enviar la solicitud.'))
        lines = super().create(vals_list)
        lines.request_id._update_route_folio()
        return lines

    def write(self, vals):
        if 'purchase_vendor_id' in vals:
            requests = self.request_id
            self.env['res.company']._with_locked_records(requests)
            requests.invalidate_recordset(['state', 'remainder_closed'])
            self.invalidate_recordset(['route_purchase_id', 'route_method', 'quantity_pending'])
            if any(
                line.request_id.state in ('done', 'cancel') or line.request_id.remainder_closed
                or (line.route_purchase_id and line.route_purchase_id.state != 'cancel')
                or (line.request_id.state != 'draft'
                    and (line.route_method != 'purchase' or line.quantity_pending <= 0))
                for line in self
            ):
                raise UserError(_('Solo puedes cambiar el proveedor de una partida de compra pendiente.'))
        routing_changed = bool({'request_id', 'route_method', 'route_warehouse_id'} & vals.keys())
        requests = self.request_id if routing_changed else self.env['branch.purchase.request']
        if {'product_id', 'quantity', 'request_id', 'route_method', 'route_warehouse_id',
            'route_destination_warehouse_id'} & vals.keys() and any(
            line.request_id.picking_id or line.request_id.cancelled or line.route_purchase_id
            or (line.request_id.purchase_id and not line.request_id.has_line_routes) for line in self
        ):
            raise UserError(_('Los productos de una solicitud enviada ya no se pueden modificar.'))
        result = super().write(vals)
        if routing_changed:
            (requests | self.request_id)._update_route_folio()
        return result

    def unlink(self):
        if any(line.request_id.picking_id or line.request_id.cancelled or line.route_purchase_id for line in self):
            raise UserError(_('Los productos de una solicitud enviada ya no se pueden eliminar.'))
        requests = self.request_id
        result = super().unlink()
        requests._update_route_folio()
        return result

    _positive_quantity = models.Constraint('CHECK(quantity > 0)', 'La cantidad debe ser mayor que cero.')


class StockMoveBranchRequest(models.Model):
    _inherit = 'stock.move'

    branch_request_line_id = fields.Many2one(
        'branch.purchase.request.line', string='Línea de solicitud de resurtido',
        copy=True, index=True, ondelete='restrict',
    )

    def copy_data(self, default=None):
        values = super().copy_data(default=default)
        if default and default.get('origin_returned_move_id'):
            for vals in values:
                vals['branch_request_line_id'] = False
        return values

    @api.constrains('branch_request_line_id', 'company_id', 'product_id')
    def _check_branch_request_link(self):
        for move in self.filtered('branch_request_line_id'):
            line = move.branch_request_line_id
            request = line.request_id
            source_company = line.route_warehouse_id.company_id or request.source_company_id
            if move.product_id != line.product_id or move.company_id not in (line._get_route_destination().company_id | source_company):
                raise ValidationError(_('El movimiento debe corresponder al producto y a una sucursal de la solicitud SRO.'))


class PurchaseOrderBranchReceipt(models.Model):
    _inherit = 'purchase.order'

    delivery_warehouse_id = fields.Many2one(
        'stock.warehouse', string='Entregar a', compute='_compute_delivery_warehouse_id',
        store=True, readonly=False,
        help='Destino indicado al proveedor. La recepción de inventario pertenece a la compañía de la compra.',
    )

    @api.depends('picking_type_id')
    def _compute_delivery_warehouse_id(self):
        for order in self:
            warehouse = order.picking_type_id.warehouse_id
            order.delivery_warehouse_id = warehouse if warehouse.purchase_receipt_role in PURCHASE_RECEIPT_ROLES else False

    @api.onchange('delivery_warehouse_id')
    def _onchange_delivery_warehouse_id(self):
        for order in self:
            warehouse = order.delivery_warehouse_id
            if warehouse and warehouse.company_id == order.company_id and warehouse.in_type_id:
                order.picking_type_id = warehouse.in_type_id

    @api.constrains('delivery_warehouse_id')
    def _check_delivery_warehouse_role(self):
        for order in self.filtered('delivery_warehouse_id'):
            warehouse = order.delivery_warehouse_id
            warehouse.check_access('read')
            if warehouse.purchase_receipt_role not in PURCHASE_RECEIPT_ROLES:
                raise ValidationError(_('Selecciona un almacén con rol Principal o Veracruz como destino de entrega.'))
    branch_request_id = fields.Many2one(
        'branch.purchase.request', string='Solicitud de resurtido',
        readonly=True, copy=False, ondelete='restrict', index=True,
    )
    has_branch_origin_sale = fields.Boolean(compute='_compute_branch_origin_documents', compute_sudo=True)
    has_branch_origin_pos = fields.Boolean(compute='_compute_branch_origin_documents', compute_sudo=True)

    @api.depends('branch_request_id.sale_order_id', 'branch_request_id.sale_line_id.order_id',
                 'branch_request_id.pos_order_id')
    def _compute_branch_origin_documents(self):
        for purchase in self:
            request = purchase.branch_request_id
            purchase.has_branch_origin_sale = bool(request.sale_order_id or request.sale_line_id.order_id)
            purchase.has_branch_origin_pos = bool(request.pos_order_id)

    def _get_branch_request_for_navigation(self):
        self.ensure_one()
        self.check_access('read')
        request = self.branch_request_id.with_context(
            allowed_company_ids=(self.env.companies | self.env.user.company_ids).ids,
        )
        request.check_access('read')
        return request

    def action_view_branch_replenishment(self):
        request = self._get_branch_request_for_navigation()
        return dict(request.get_formview_action(), context=dict(request.env.context))

    def action_view_branch_origin_sale(self):
        request = self._get_branch_request_for_navigation()
        return dict(request.action_view_origin_sale(), context=dict(request.env.context))

    def action_view_branch_origin_pos(self):
        request = self._get_branch_request_for_navigation()
        return dict(request.action_view_origin_pos(), context=dict(request.env.context))

    @api.model
    def _branch_default_purchase_operation(self, company):
        preferred = company.branch_warehouse_id
        if preferred.purchase_receipt_role in PURCHASE_RECEIPT_ROLES and preferred.in_type_id:
            return preferred.in_type_id
        warehouses = self.env['stock.warehouse'].with_company(company).search([
            ('company_id', '=', company.id), ('purchase_receipt_role', 'in', PURCHASE_RECEIPT_ROLES),
            ('in_type_id', '!=', False),
        ], order='id')
        return (warehouses.filtered(lambda warehouse: warehouse.purchase_receipt_role == 'principal')
                or warehouses)[:1].in_type_id

    @api.onchange('company_id')
    def _onchange_company_id(self):
        result = super()._onchange_company_id()
        for order in self.filtered('company_id'):
            warehouse = order.picking_type_id.warehouse_id
            if (warehouse.company_id != order.company_id
                    or warehouse.purchase_receipt_role not in PURCHASE_RECEIPT_ROLES):
                order.picking_type_id = order._branch_default_purchase_operation(order.company_id)
        return result

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        if 'picking_type_id' in fields_list and not self.env.context.get('default_picking_type_id'):
            company = self.env['res.company'].browse(
                values.get('company_id') or self.env.context.get('default_company_id') or self.env.company.id)
            operation = self._branch_default_purchase_operation(company)
            if operation:
                values['picking_type_id'] = operation.id
        return values

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('company_id') and not vals.get('picking_type_id'):
                company = self.env['res.company'].browse(vals['company_id'])
                operation = self._branch_default_purchase_operation(company)
                if operation:
                    vals['picking_type_id'] = operation.id
        return super().create(vals_list)

    def _check_branch_purchase_receipt(self):
        for order in self:
            warehouse = order.picking_type_id.warehouse_id
            destination = order.delivery_warehouse_id or warehouse
            if destination.purchase_receipt_role not in PURCHASE_RECEIPT_ROLES:
                raise ValidationError(_('Selecciona un almacén Principal o Veracruz en Entregar a.'))
            if warehouse.company_id != order.company_id or order.picking_type_id.code != 'incoming':
                raise ValidationError(_('Selecciona una recepción de inventario de la compañía de la compra.'))

    def button_confirm(self):
        self._check_branch_purchase_receipt()
        return super().button_confirm()

    def button_approve(self, force=False):
        self._check_branch_purchase_receipt()
        return super().button_approve(force=force)


class StockPickingBranchReceipt(models.Model):
    _inherit = 'stock.picking'

    branch_direction = fields.Selection([
        ('outbound', 'Salida entre sucursales'), ('inbound', 'Entrada entre sucursales'),
    ], string='Movimiento entre sucursales', compute='_compute_branch_direction', store=True, copy=False, index=True)
    branch_source_picking_id = fields.Many2one(
        'stock.picking', string='Salida de origen', readonly=True, copy=False, ondelete='restrict',
    )
    branch_purchase_receipt_id = fields.Many2one(
        'stock.picking', string='Recepción de compra', readonly=True, copy=False, index=True,
        check_company=True, ondelete='restrict',
    )
    branch_receipt_transfer_ids = fields.One2many(
        'stock.picking', 'branch_purchase_receipt_id', string='Traslados internos',
    )
    _unique_branch_receipt = models.Constraint(
        'UNIQUE(branch_source_picking_id)', 'Esta salida ya tiene una entrada vinculada.',
    )

    def action_view_branch_source(self):
        self.ensure_one()
        if self.branch_source_picking_id:
            return {
                'type': 'ir.actions.act_window', 'res_model': 'stock.picking', 'view_mode': 'form',
                'res_id': self.branch_source_picking_id.id,
            }

    def action_view_branch_purchase_receipt(self):
        self.ensure_one()
        return self.branch_purchase_receipt_id.get_formview_action()

    def action_view_branch_receipt_transfers(self):
        self.ensure_one()
        transfers = self.branch_receipt_transfer_ids
        if len(transfers) == 1:
            return transfers.get_formview_action()
        return {
            'type': 'ir.actions.act_window', 'name': _('Traslados internos'),
            'res_model': 'stock.picking', 'view_mode': 'list,form',
            'domain': [('branch_purchase_receipt_id', '=', self.id)],
        }

    def _create_transfers_from_purchase_receipt(self):
        self.ensure_one()
        warehouse = self.location_dest_id.warehouse_id
        received_moves = self.move_ids.filtered(
            lambda move: move.state == 'done' and move.product_uom.compare(move.quantity, 0) > 0
        )
        for purchase, moves in received_moves.sudo().grouped(lambda move: move.purchase_line_id.order_id).items():
            linked_request = purchase.branch_request_id
            if (not linked_request or linked_request.company_id.id not in self.env.user.company_ids.ids
                    or linked_request.company_id.root_id.id != self.company_id.root_id.id):
                continue
            request = linked_request.with_env(self.env).with_company(linked_request.company_id.with_env(self.env))
            self.env['res.company']._with_locked_records(request)
            request.invalidate_recordset(['line_ids', 'cancelled', 'remainder_closed', 'warehouse_id'])
            if request.cancelled or request.remainder_closed or not request.warehouse_id:
                continue
            lines = request.line_ids
            lines.invalidate_recordset([
                'route_method', 'route_warehouse_id', 'route_destination_warehouse_id', 'route_purchase_id', 'move_ids',
                'quantity_pending', 'source_free_qty',
            ])
            product_ids = set(moves.product_id.ids)
            candidates = lines.filtered(lambda line:
                line.route_method == 'purchase' and line.route_purchase_id.id == purchase.id
                and line.route_warehouse_id == warehouse and line.product_id.id in product_ids
            )
            direct_lines = candidates.filtered(lambda line: line._get_route_destination() == warehouse)
            if direct_lines:
                lines_by_product = {line.product_id.id: line.id for line in direct_lines}
                for move in moves.with_env(request.env).filtered(lambda move: not move.branch_request_line_id):
                    line_id = lines_by_product.get(move.product_id.id)
                    if line_id:
                        move.branch_request_line_id = line_id
            request._create_pickings_for_lines(
                request._get_ready_transfer_lines(candidates - direct_lines), purchase_receipt=self,
            )

    @api.depends('move_ids.branch_request_line_id.request_id.warehouse_id.company_id',
                 'move_ids.branch_request_line_id.request_id.source_company_id',
                 'move_ids.branch_request_line_id.route_warehouse_id.company_id',
                 'move_ids.branch_request_line_id.route_destination_warehouse_id.company_id',
                 'company_id', 'location_id', 'location_dest_id')
    def _compute_branch_direction(self):
        for picking in self:
            lines = picking.move_ids.branch_request_line_id
            request = lines.request_id
            source_company = lines.route_warehouse_id.company_id or request.source_company_id
            destinations = lines.grouped(lambda line: line._get_route_destination().company_id)
            picking.branch_direction = False
            if len(request) != 1 or len(source_company) != 1 or len(destinations) != 1:
                continue
            destination_company = next(iter(destinations))
            if destination_company == source_company:
                continue
            if picking.company_id == source_company and picking.location_dest_id.usage == 'customer':
                picking.branch_direction = 'outbound'
            elif picking.company_id == destination_company and picking.location_id.usage == 'supplier':
                picking.branch_direction = 'inbound'

    def _receive_interbranch_transfer(self):
        self.ensure_one()
        if self.branch_direction != 'outbound' or self.state != 'done':
            return
        lock = self.env['res.company']._with_locked_records
        lock(self)
        request = self.move_ids.branch_request_line_id.request_id
        if len(request) != 1:
            raise ValidationError(_('La salida entre sucursales debe corresponder a una sola solicitud SRO.'))
        destinations = self.move_ids.branch_request_line_id.grouped(lambda line: line._get_route_destination())
        if len(destinations) != 1:
            raise ValidationError(_('La salida entre sucursales debe corresponder a un solo almacén destino.'))
        warehouse = next(iter(destinations))
        destination_company = warehouse.company_id
        Receipt = request._with_route_companies().env['stock.picking'].with_company(destination_company)
        receipt = Receipt.search([('branch_source_picking_id', '=', self.id)], limit=1)
        if receipt:
            if receipt.state != 'done':
                raise UserError(_('La entrada vinculada está pendiente. Revisa el movimiento antes de reintentar.'))
            return receipt
        warehouse = warehouse.with_company(destination_company)
        if not warehouse.in_type_id:
            raise UserError(_('Configura la operación de recepción de la sucursal destino.'))
        supplier_location = self.env.ref('stock.stock_location_suppliers')
        commands = []
        for move in self.move_ids.filtered(lambda item: item.state == 'done' and item.quantity > 0):
            detail_commands = []
            for detail in move.move_line_ids.filtered(lambda item: item.quantity > 0):
                lot = detail.lot_id
                if lot and lot.company_id and lot.company_id != destination_company:
                    Lot = self.env['stock.lot'].with_company(destination_company)
                    lot = Lot.search([
                        ('name', '=', detail.lot_id.name), ('product_id', '=', detail.product_id.id),
                        ('company_id', 'in', [False, destination_company.id]),
                    ], limit=1) or Lot.create({
                        'name': detail.lot_id.name, 'product_id': detail.product_id.id,
                        'company_id': destination_company.id,
                    })
                detail_commands.append(Command.create({
                    'company_id': destination_company.id, 'product_id': detail.product_id.id,
                    'product_uom_id': detail.product_uom_id.id, 'quantity': detail.quantity,
                    'location_id': supplier_location.id, 'location_dest_id': warehouse.lot_stock_id.id,
                    'lot_id': lot.id, 'owner_id': detail.owner_id.id,
                }))
            commands.append(Command.create({
                'company_id': destination_company.id, 'product_id': move.product_id.id,
                'product_uom': move.product_uom.id, 'product_uom_qty': move.quantity,
                'location_id': supplier_location.id, 'location_dest_id': warehouse.lot_stock_id.id,
                'branch_request_line_id': move.branch_request_line_id.id,
                'move_line_ids': detail_commands,
            }))
        if not commands:
            return
        receipt = Receipt.create({
            'company_id': destination_company.id, 'picking_type_id': warehouse.in_type_id.id,
            'branch_direction': 'inbound', 'branch_source_picking_id': self.id,
            'partner_id': self.company_id.partner_id.id, 'origin': request.name,
            'location_id': supplier_location.id, 'location_dest_id': warehouse.lot_stock_id.id,
            'move_ids': commands,
        })
        receipt.move_ids.move_line_ids.write({'picking_id': receipt.id})
        receipt.action_confirm()
        receipt.move_ids.picked = True
        receipt._action_done()
        request.message_post(body=_('Salida %(outgoing)s de %(source)s recibida en %(destination)s con entrada %(incoming)s.',
                                    outgoing=self.name, source=self.company_id.name,
                                    destination=destination_company.name, incoming=receipt.name))
        return receipt

    def _action_done(self):
        receipts = self.filtered(lambda picking:
            picking.state not in ('done', 'cancel') and picking.picking_type_code == 'incoming'
            and picking.move_ids.purchase_line_id
        )
        for picking in self:
            if picking.picking_type_code == 'incoming' and picking.move_ids.purchase_line_id:
                warehouse = picking.location_dest_id.warehouse_id
                purchases = picking.move_ids.purchase_line_id.order_id.sudo()
                approved_route = all(
                    purchase.state in ('purchase', 'done') and purchase.picking_type_id.warehouse_id == warehouse
                    for purchase in purchases
                )
                if (not warehouse or warehouse.company_id != picking.company_id
                        or (warehouse.purchase_receipt_role not in PURCHASE_RECEIPT_ROLES and not approved_route)):
                    raise ValidationError(_('Los materiales de compras solo pueden recibirse en Principal o Veracruz de la misma empresa.'))
        result = super()._action_done()
        for receipt in receipts.filtered(lambda picking: picking.state == 'done'):
            receipt._create_transfers_from_purchase_receipt()
        return result
