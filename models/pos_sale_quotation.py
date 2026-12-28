import base64
import math

from odoo import api, Command, fields, models, _
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

from ..utils.pricing_selection import TINT_PRICE_ORIGINS
from .sale_tint import _TINT_OPERATION

_QUOTATION_OPERATION = object()
_QUOTATION_PRINT = object()


class PosOrderQuotation(models.Model):
    _inherit = 'pos.order'

    generated_quotation_id = fields.Many2one('sale.order', string='Cotización creada', readonly=True,
                                             copy=False, check_company=True, ondelete='restrict')

    @api.model
    def _load_pos_data_fields(self, config):
        names = super()._load_pos_data_fields(config)
        # An empty native list means every accessible field. Do not load links
        # to accounting-only models for ordinary cashiers when cancelling a ticket.
        accessible = self.fields_get()
        names = names or list(accessible)
        return [name for name in names if name in accessible and (
            not self._fields[name].relational
            or self.env[self._fields[name].comodel_name].has_access('read'))]

    @api.model_create_multi
    def create(self, values_list):
        if any(values.get('generated_quotation_id') for values in values_list):
            raise UserError(_('La cotización se asigna al convertir el ticket.'))
        return super().create(values_list)

    def write(self, values):
        if 'generated_quotation_id' in values and self.env.context.get('_quotation_operation') is not _QUOTATION_OPERATION:
            if any(order.generated_quotation_id.id != (values['generated_quotation_id'] or False) for order in self):
                raise UserError(_('La cotización se asigna al convertir el ticket.'))
            # POS serialization also sends unchanged readonly fields, including False.
            values = dict(values)
            values.pop('generated_quotation_id')
        protected = {'state', 'lines', 'payment_ids', 'partner_id', 'pricelist_id', 'fiscal_position_id',
                     'session_id', 'amount_paid', 'amount_total', 'amount_tax', 'amount_return'}
        if (protected.intersection(values) and self.filtered('generated_quotation_id')
                and values != {'state': 'cancel'}):
            raise UserError(_('El ticket convertido ya no se modifica ni se cobra. Recupera su cotización.'))
        return super().write(values)

    def get_generated_sale_quotation(self, expected=None):
        self.ensure_one()
        self.check_access('read')
        quotation = self.generated_quotation_id
        if quotation:
            self._check_quotation_ticket_snapshot(expected)
            quotation.check_access('read')
            return self._quotation_result(quotation)
        return False

    @api.model
    def create_sale_quotation_from_ui(self, order, expected=None):
        """Create a quotation from an in-memory ticket, without a POS sale."""
        self._check_pos_quotation_user()
        if not order.get('uuid') or order.get('state') != 'draft':
            raise UserError(_('Solo se puede cotizar un ticket pendiente, sin cobrar.'))
        uuid = order['uuid']
        with self.env.cr.savepoint():
            self._lock_sale_quotation_uuid(uuid)
            quotation = self.env['sale.order'].sudo().search([('pos_quotation_uuid', '=', uuid)], limit=1)
            if quotation:
                quotation = quotation.with_user(self.env.user)
                quotation.check_access('read')
                if expected is not None and quotation.pos_quotation_snapshot != expected:
                    raise UserError(_('El ticket ya se convirtió con otros datos. Recupera su cotización.'))
                return self._quotation_result(quotation)
            ticket = self.search([('uuid', '=', uuid)], limit=1)
            if ticket:
                self.env['res.company']._with_locked_records(ticket)
                ticket.invalidate_recordset()
                quotation = ticket.get_generated_sale_quotation(expected)
                if quotation:
                    return quotation
                ticket.check_access('write')
                if (ticket.state != 'draft' or ticket.payment_ids or ticket.amount_paid
                        or ticket.account_move or ticket.picking_ids):
                    raise UserError(_('El ticket debe estar pendiente y sin pagos ni entregas.'))
                if ticket.session_id.id != order.get('session_id'):
                    raise UserError(_('El ticket pertenece a otra sesión. Sincroniza la caja.'))
            virtual = self._quotation_ticket_from_ui(order)
            result = virtual.action_create_sale_quotation(expected)
            quotation = self.env['sale.order'].browse(result['id'])
            quotation.with_context(_quotation_operation=_QUOTATION_OPERATION).write({
                'pos_quotation_uuid': uuid, 'pos_quotation_session_id': virtual.session_id.id,
                'pos_quotation_snapshot': expected,
            })
            if ticket:
                # This is the same accessible, unpaid draft checked above. Remove
                # its synced copy instead of generating a cancellation for reports.
                ticket.sudo().unlink()
            return result

    @api.model
    def print_sale_quotation_from_ui(self, order):
        self._check_pos_quotation_user()
        if order.get('state') != 'draft':
            raise UserError(_('Solo puedes imprimir la cotización desde una orden pendiente.'))
        with self.env.cr.savepoint() as temporary:
            ticket = self._quotation_ticket_from_ui(order).with_context(_quotation_print=_QUOTATION_PRINT)
            quotation = ticket.action_create_sale_quotation()
            pdf = self._render_sale_quotation_pdf(quotation['id'])
            temporary.close(rollback=True)
        return pdf

    @api.model
    def print_linked_sale_quotation_from_ui(self, quotation_id):
        self._check_pos_quotation_user()
        if type(quotation_id) is not int or quotation_id <= 0:
            raise UserError(_('La referencia de la cotización no es válida.'))
        quotation = self.env['sale.order'].browse(quotation_id).exists()
        if not quotation:
            raise UserError(_('La cotización ya no está disponible.'))
        quotation.check_access('read')
        return self._render_sale_quotation_pdf(quotation.id)

    @api.model
    def _render_sale_quotation_pdf(self, quotation_id):
        pdf, _format = self.env['ir.actions.report'].with_context(
            force_report_rendering=True,
        )._render_qweb_pdf('sale.action_report_saleorder', [quotation_id])
        return base64.b64encode(pdf).decode('ascii')

    @api.model
    def _lock_sale_quotation_uuid(self, uuid):
        if not isinstance(uuid, str) or not uuid or len(uuid) > 64:
            raise UserError(_('Referencia de ticket inválida.'))
        self.env.cr.execute("SELECT pg_advisory_xact_lock(hashtext('pos.sale.quotation'), hashtext(%s))", [uuid])

    @api.model
    def _quotation_ticket_from_ui(self, order):
        if order.get('payment_ids') or order.get('amount_paid') or order.get('is_refund'):
            raise UserError(_('Solo se puede cotizar un ticket sin pagos ni devoluciones.'))
        session = self.env['pos.session'].browse(order.get('session_id')).exists()
        session.check_access('read')
        if not session or session.company_id not in self.env.companies or session.state != 'opened':
            raise UserError(_('Usa una sesión abierta de la compañía activa.'))
        names = ['uuid', 'partner_id', 'pricelist_id', 'fiscal_position_id', 'amount_total',
                 'amount_tax', 'amount_return', 'pos_reference', 'name', 'tracking_number']
        values = {name: order[name] for name in names if name in order}
        values.update(session_id=session.id, company_id=session.company_id.id, state='draft', amount_paid=0)
        virtual = self.with_company(session.company_id).new(values)
        line_names = ['uuid', 'product_id', 'qty', 'price_unit', 'discount', 'price_subtotal',
                      'price_subtotal_incl', 'full_product_name', 'customer_note', 'tint_color_code',
                      'sale_order_line_id', 'sale_order_origin_id', 'refunded_orderline_id', 'advance_source_ref',
                      'price_origin', 'price_origin_label', 'pricing_rule_type', 'pricing_rule_origin', 'pricing_rule_id',
                      'promo_reward_id', 'original_price_unit', 'price_extra', 'is_reward_line']
        lines = self.env['pos.order.line']
        parents = {}
        identifiers = {}
        for command in order.get('lines', []):
            if len(command) < 3 or command[0] not in (Command.CREATE, Command.UPDATE):
                continue
            data = command[2]
            line_values = {name: data[name] for name in line_names if name in data}
            rule = line_values.get('pricing_rule_id')
            if isinstance(rule, dict):
                # Older POS assets can serialize a loaded agreement as a record object.
                rule = rule.get('id')
            line_values['pricing_rule_id'] = rule if type(rule) is int and rule > 0 else False
            tax_ids = []
            for tax_command in data.get('tax_ids') or []:
                # POS serializes many2many values as IDs as well as ORM
                # commands, depending on whether the relation was modified.
                if isinstance(tax_command, int) and not isinstance(tax_command, bool):
                    tax_ids.append(tax_command)
                elif not isinstance(tax_command, (list, tuple)) or not tax_command:
                    raise UserError(_('Los impuestos del ticket tienen un formato inválido. Recarga la caja.'))
                elif tax_command[0] == Command.SET:
                    tax_ids = list(tax_command[2])
                elif tax_command[0] == Command.LINK:
                    tax_ids.append(tax_command[1])
                elif tax_command[0] == Command.CLEAR:
                    tax_ids = []
                elif tax_command[0] == Command.UNLINK:
                    tax_ids = [tax_id for tax_id in tax_ids if tax_id != tax_command[1]]
            line_values.update(order_id=virtual, tax_ids=[Command.set(tax_ids)])
            line = self.env['pos.order.line'].new(line_values)
            lines |= line
            identifiers[line.uuid] = line
            if command[1]:
                identifiers[command[1]] = line
            parents[line.uuid] = data.get('combo_parent_id')
        virtual.lines = lines
        mapping = order.get('relations_uuid_mapping', {}).get('pos.order.line', {})
        for line in lines:
            parent = mapping.get(line.uuid, {}).get('combo_parent_id') or parents[line.uuid]
            if parent:
                if parent not in identifiers:
                    raise UserError(_('La fórmula del entintado está incompleta. Vuelve a agregarlo.'))
                line.combo_parent_id = identifiers[parent]
        return virtual

    @api.model
    def _process_order(self, order, existing_order):
        if order.get('uuid'):
            self._lock_sale_quotation_uuid(order['uuid'])
            if self.env['sale.order'].sudo().search_count([('pos_quotation_uuid', '=', order['uuid'])]):
                raise UserError(_('Este ticket ya se convirtió en cotización. Recupérala desde Cotización/Orden.'))
        if existing_order:
            self.env['res.company']._with_locked_records(existing_order)
            existing_order.invalidate_recordset()
            if existing_order.generated_quotation_id:
                raise UserError(_('Este ticket ya se convirtió en la cotización %s. Recupérala desde Cotización/Orden.') % existing_order.generated_quotation_id.name)
        return super()._process_order(order, existing_order)

    def _check_quotation_ticket_snapshot(self, expected):
        if expected is None:
            return
        current = {'partner_id': self.partner_id.id, 'pricelist_id': self.pricelist_id.id,
                   'fiscal_position_id': self.fiscal_position_id.id}
        if any(expected.get(key) != value for key, value in current.items()):
            raise UserError(_('El cliente o la tarifa cambió. Sincroniza el ticket y vuelve a intentar.'))
        stored = {line.uuid: line for line in self.lines}
        sent = expected.get('lines', [])
        if len(sent) != len(stored) or {item[0] for item in sent if len(item) == 8} != set(stored):
            raise UserError(_('El ticket todavía está sincronizándose o cambió en otra caja. Espera y vuelve a intentar.'))
        for uuid, product, qty, price, discount, parent, note, color in sent:
            line = stored[uuid]
            # Older tickets can still send null for a component's zero discount.
            if discount is None:
                discount = 0
            if (product != line.product_id.id or parent != (line.combo_parent_id.uuid or False)
                    or note != (line.customer_note or '') or color != (line.tint_color_code or False)
                    or any(not isinstance(value, (int, float)) or not math.isfinite(value)
                           or not math.isclose(value, saved, rel_tol=1e-9, abs_tol=1e-7)
                           for value, saved in [(qty, line.qty), (price, line.price_unit), (discount, line.discount)])):
                raise UserError(_('El ticket todavía está sincronizándose o cambió en otra caja. Espera y vuelve a intentar.'))

    def action_create_sale_quotation(self, expected=None):
        self.ensure_one()
        self.check_access('write')
        self._check_pos_quotation_user()
        with self.env.cr.savepoint():
            if self.id:
                self.env['res.company']._with_locked_records(self)
                self.invalidate_recordset()
            self._check_quotation_ticket_snapshot(expected)
            if self.generated_quotation_id:
                self.generated_quotation_id.check_access('read')
                return self._quotation_result(self.generated_quotation_id)
            try:
                self.env['sale.order'].check_access('create')
            except AccessError:
                raise AccessError(_('Tu usuario necesita permiso para crear cotizaciones en Ventas, además del acceso a Punto de Venta.')) from None
            if (self.state != 'draft' or self.session_id.state != 'opened'
                    or self.company_id not in self.env.companies):
                raise UserError(_('Usa un ticket pendiente de una sesión abierta de la compañía activa.'))
            if self.id:
                self.env['res.company']._with_locked_records(self.lines)
                self.lines.invalidate_recordset()
            if not self.partner_id or not self.lines:
                raise UserError(_('Selecciona un cliente y agrega productos antes de crear la cotización.'))
            if self.payment_ids or self.amount_paid or self.account_move or self.picking_ids:
                raise UserError(_('El ticket debe estar sin pagos, facturas ni salidas de inventario.'))
            if self.lines.filtered(lambda line: line.sale_order_line_id or line.sale_order_origin_id
                                   or line.refunded_orderline_id or line._is_accounting_advance_line()):
                raise UserError(_('No conviertas anticipos, devoluciones ni tickets que ya provienen de una orden de venta.'))
            self._check_colorant_lines()
            if any(not all(math.isfinite(value) for value in (line.qty, line.price_unit, line.discount))
                   or line.qty <= 0 or not 0 <= line.discount <= 100 for line in self.lines):
                raise UserError(_('Revisa las cantidades, precios y descuentos del ticket.'))
            if self.lines.filtered(lambda line: line.combo_parent_id and line.product_id.tint_role != 'colorant'):
                raise UserError(_('Este ticket contiene un combo comercial. Cotízalo desde Ventas antes de cobrarlo en caja.'))
            pricelist = self._quotation_pricelist()
            reference = self.pos_reference or self.name
            printing = self.env.context.get('_quotation_print') is _QUOTATION_PRINT
            order_promo_reward = self.lines.filtered(
                lambda l: l.promo_reward_id and l.promo_reward_id.discount_applicability == 'order'
            )[:1].promo_reward_id
            quotation_vals = {
                'state': 'draft',
                'partner_id': self.partner_id.id, 'company_id': self.company_id.id,
                'pricelist_id': pricelist.id, 'fiscal_position_id': self.fiscal_position_id.id,
                'warehouse_id': self.config_id.warehouse_id.id,
                'user_id': self.partner_id._contact_sale_owner().id,
                'team_id': self.config_id.crm_team_id.id, 'origin': reference,
            }
            if printing:
                quotation_vals['name'] = (
                    f'Pdv - {self.tracking_number}' if self.tracking_number
                    else reference or _('Borrador de caja')
                )
            if order_promo_reward:
                quotation_vals['order_promo_reward_id'] = order_promo_reward.id
            quotation = self.env['sale.order'].with_company(self.company_id).create(quotation_vals)
            for sequence, line in enumerate(self.lines.filtered(lambda item: not item.combo_parent_id and not (item.is_reward_line and item.price_unit < 0)), 1):
                if not line.product_id.sale_ok or not line.product_id.active:
                    raise UserError(_('El producto %s no está habilitado para Ventas.') % line.product_id.display_name)
                if line.product_id.type == 'combo':
                    raise UserError(_('Los combos comerciales se cotizan desde Ventas.'))
                snapshot = self._quotation_tint_snapshot(line)
                description = '\n'.join(filter(None, [
                    quotation._tint_base_description(snapshot) if snapshot
                    else line.full_product_name or line.product_id.display_name,
                    line.customer_note]))
                if snapshot and line.price_origin in TINT_PRICE_ORIGINS and line.price_origin_label:
                    origin, origin_label = line.price_origin, line.price_origin_label
                    snapshot.update(price_origin=origin, price_origin_label=origin_label)
                elif snapshot:
                    origin, origin_label = 'tint', _('Precio del entintado: base más colorantes')
                else:
                    origin = line.price_origin or 'manual'
                    origin_label = (line.price_origin_label or line.pricing_rule_origin
                                    or _('Precio conservado del Punto de Venta'))
                values = {'order_id': quotation.id, 'sequence': sequence * 10,
                          'product_id': line.product_id.id, 'product_uom_id': line.product_id.uom_id.id,
                          'product_uom_qty': line.qty, 'price_unit': line.price_unit,
                          'original_price_unit': line.original_price_unit or line._get_original_price(),
                          'technical_price_unit': line.price_unit, 'discount': line.discount,
                          'technical_discount': line.discount,
                          'price_origin': origin, 'price_origin_label': origin_label,
                          'pricing_rule_type': line.pricing_rule_type or 'none',
                          'pricing_rule_origin': line.pricing_rule_origin or False,
                          'pricing_rule_id': line.pricing_rule_id.id,
                          'promo_reward_id': line.promo_reward_id.id,
                          'tax_ids': [Command.set(line.tax_ids_after_fiscal_position.ids)], 'name': description}
                if snapshot:
                    values.update(tint_snapshot=snapshot, tint_container_qty=line.qty)
                self.env['sale.order.line'].with_context(_tint_operation=_TINT_OPERATION, skip_manual_discount_breakdown=True).create(values)
            if self.currency_id.compare_amounts(quotation.amount_total, self.amount_total):
                raise UserError(_('El total de la cotización difiere del ticket. Revisa impuestos, redondeos o promociones; no se convirtió el ticket.'))
            if self.id:
                self.with_context(_quotation_operation=_QUOTATION_OPERATION).write({'generated_quotation_id': quotation.id})
                self.action_pos_order_cancel()
            if not printing:
                quotation.message_post(body=_('Cotización creada desde el ticket %s, sin cobro ni salida de inventario.') % reference)
            return self._quotation_result(quotation)

    @api.model
    def _check_pos_quotation_user(self):
        if not self.env.user.has_group('point_of_sale.group_pos_user'):
            raise AccessError(_('Se requieren permisos de Punto de Venta.'))

    @api.model
    def _quotation_result(self, quotation):
        return {'id': quotation.id, 'name': quotation.name}

    def _quotation_pricelist(self):
        self.ensure_one()
        if self.pricelist_id:
            if self.pricelist_id.currency_id != self.currency_id:
                raise UserError(_('La tarifa seleccionada en el ticket no coincide con la moneda de la caja.'))
            return self.pricelist_id
        candidates = (self.config_id.pricelist_id
                      | self.partner_id.with_company(self.company_id).property_product_pricelist)
        matching = candidates.filtered(lambda item: item.active and item.currency_id == self.currency_id
                                      and (not item.company_id or item.company_id == self.company_id))
        if matching:
            return matching[:1]
        # With pricelists disabled, POS sells at card prices in its own currency.
        # A matching sales pricelist supplies the quotation currency; line prices stay frozen.
        domain = [('currency_id', '=', self.currency_id.id),
                  '|', ('company_id', '=', False), ('company_id', '=', self.company_id.id)]
        matching = self.env['product.pricelist'].search(domain, limit=1)
        if not matching:
            # Creating this currency-only bridge does not grant pricelist administration
            # to the cashier, nor enable or change the POS pricing configuration.
            self.env['res.company']._with_locked_records(self.company_id)
            Pricelist = self.env['product.pricelist'].sudo().with_company(self.company_id)
            matching = Pricelist.search(domain, limit=1)
            if not matching:
                matching = Pricelist.create({
                    'name': _('Cotizaciones de Punto de Venta — %s') % self.currency_id.name,
                    'currency_id': self.currency_id.id, 'company_id': self.company_id.id,
                })
            matching = matching.with_env(self.env)
        return matching

    def _quotation_tint_snapshot(self, line):
        children = line.combo_line_ids
        if not children and not line.tint_color_code:
            return {}
        if (line.product_id.tint_role != 'base' or not children or line.qty != int(line.qty)
                or any(child.product_id.tint_role != 'colorant' or child.price_unit for child in children)):
            raise UserError(_('El entintado debe incluir una base y su fórmula completa de colorantes sin precio separado.'))
        point = self.env.ref('entintados_pdv.uom_tint_point')
        color_name = line.tint_color_name or line.tint_color_id.name or ''
        snapshot = {'name': color_name or line.tint_color_code or line.product_id.name,
                    'color_id': line.tint_color_id.id, 'color_name': color_name,
                    'color_code': line.tint_color_code or '',
                    'size_name': line.product_id.tint_size_id.display_name, 'formula_id': False,
                    'base_id': line.product_id.id, 'base_only': True, 'currency_id': self.currency_id.id,
                    'line_id': line.product_id.lines_product_id.id, 'scheme_id': line.product_id.scheme_id.id,
                    'unit_price': line.price_unit, 'pos_discount': line.discount, 'doses': []}
        for child in children:
            if not child.product_id.is_storable or not child.product_id.uom_id._has_common_reference(point):
                raise UserError(_('Revisa la unidad y el inventario del colorante %s.') % child.product_id.display_name)
            # The POS tint builder stores the child quantity in formula points,
            # even when inventory tracks the colorant in ounces.
            points = child.qty / line.qty
            snapshot['doses'].append({'product_id': child.product_id.id, 'name': child.product_id.display_name,
                                      'points': points, 'unit_price': 0})
        return snapshot


class SaleOrderPosQuotation(models.Model):
    _inherit = 'sale.order'

    pos_quotation_uuid = fields.Char(copy=False, readonly=True, index=True)
    pos_quotation_session_id = fields.Many2one('pos.session', copy=False, readonly=True, check_company=True)
    pos_quotation_snapshot = fields.Json(copy=False, readonly=True)
    pos_has_active_invoice = fields.Boolean(
        compute='_compute_pos_has_active_invoice', search='_search_pos_has_active_invoice',
    )
    _pos_quotation_uuid_unique = models.Constraint('UNIQUE(pos_quotation_uuid)', 'El ticket ya tiene una cotización.')

    @api.depends('invoice_status', 'order_line.is_downpayment', 'order_line.invoice_lines.move_id.state',
                 'order_line.invoice_lines.move_id.move_type',
                 'order_line.invoice_lines.move_id.is_advance_invoice',
                 'order_line.invoice_lines.move_id.l10n_mx_edi_cfdi_state')
    def _compute_pos_has_active_invoice(self):
        invoiced = self.sudo().filtered_domain(self._pos_active_invoice_domain())
        for order in self:
            order.pos_has_active_invoice = order in invoiced

    def _search_pos_has_active_invoice(self, operator, value):
        if operator not in ('in', 'not in'):
            return NotImplemented
        values = set(value) if operator == 'in' else {True, False} - set(value)
        if len(values) != 1:
            return Domain(bool(values))
        domain = self._pos_active_invoice_domain()
        return domain if True in values else ~domain

    @api.model
    def _pos_active_invoice_domain(self):
        active_invoice = (
            Domain('move_type', '=', 'out_invoice') & Domain('is_advance_invoice', '=', False)
            & (Domain('state', 'in', ('draft', 'posted'))
               | Domain('l10n_mx_edi_cfdi_state', 'in', ('sent', 'global_sent', 'cancel_requested')))
        )
        # Cashiers must see the exclusion even if record rules hide the invoice itself.
        return Domain('invoice_status', '=', 'invoiced') | Domain(
            'order_line', 'any!', Domain('is_downpayment', '=', False)
            & Domain('invoice_lines', 'any!', Domain('move_id', 'any!', active_invoice)),
        )

    @api.model
    def _load_pos_data_fields(self, config):
        return list(dict.fromkeys(super()._load_pos_data_fields(config) + ['order_promo_reward_id']))

    @api.model_create_multi
    def create(self, values_list):
        if any(values.get('pos_quotation_uuid') for values in values_list):
            raise UserError(_('La referencia de caja se asigna al crear la cotización desde POS.'))
        return super().create(values_list)

    def write(self, values):
        if ({'pos_quotation_uuid', 'pos_quotation_session_id', 'pos_quotation_snapshot'} & values.keys()
                and self.env.context.get('_quotation_operation') is not _QUOTATION_OPERATION):
            raise UserError(_('No se puede cambiar la referencia de la cotización de caja.'))
        return super().write(values)


class StockPickingPosQuotation(models.Model):
    _inherit = 'stock.picking'

    def _create_move_from_pos_order_lines(self, lines):
        # Colorants of a tint brought from Sales are consumed from its frozen recipe instead.
        lines = lines.filtered(lambda line: not line._is_imported_tint_colorant())
        # Native POS groups equal products. Separate recipes that use the same base.
        tinted =lines.filtered(lambda line: line.sale_order_line_id and line.sale_order_line_id._tint_recipe().get('base_only'))
        for sale_line in tinted.sale_order_line_id:
            super()._create_move_from_pos_order_lines(tinted.filtered(lambda line: line.sale_order_line_id == sale_line))
        if lines - tinted:
            return super()._create_move_from_pos_order_lines(lines - tinted)

    def _prepare_stock_move_vals(self, first_line, order_lines):
        values = super()._prepare_stock_move_vals(first_line, order_lines)
        sale_line = order_lines.sale_order_line_id
        if len(sale_line) == 1 and sale_line._tint_recipe().get('base_only'):
            values['pos_tint_sale_line_id'] = sale_line.id
            values['description_picking'] = sale_line.tint_color_description or ''
        return values


class SaleOrderLinePosQuotation(models.Model):
    _inherit = 'sale.order.line'

    @api.model
    def _load_pos_data_fields(self, config):
        return list(dict.fromkeys(super()._load_pos_data_fields(config) + [
            'tint_snapshot', 'tint_container_qty', 'tint_display_name', 'tint_note', 'promo_reward_id',
            'linked_line_id', 'combo_item_id', 'product_no_variant_attribute_value_ids', 'original_price_unit',
        ]))


class StockMovePosQuotation(models.Model):
    _inherit = 'stock.move'

    pos_tint_sale_line_id = fields.Many2one('sale.order.line', readonly=True, copy=False, check_company=True,
                                           ondelete='restrict', string='Entintado de venta cobrado en caja')

    def _tint_sale_line(self):
        line = super()._tint_sale_line()
        move = self
        while not line and move:
            line = move.pos_tint_sale_line_id
            move = move.origin_returned_move_id
        return line
