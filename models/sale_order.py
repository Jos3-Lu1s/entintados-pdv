from odoo import models, fields, api, _
from odoo.exceptions import ValidationError, UserError
from odoo.tools import float_compare, float_round
from collections import defaultdict
from markupsafe import Markup

from ..utils.origin_badge import format_origin_badge
from .loyalty_line_promotion import LINE_PROMOTION_PROGRAM_TYPES

CREATE_QUOTATION_ACTIVITY_XMLID = 'entintados_pdv.mail_activity_type_create_quotation'
CONFIRM_QUOTATION_ACTIVITY_XMLID = 'entintados_pdv.mail_activity_type_confirm_quotation'
PROMOTION_NOTIFICATION_THRESHOLD = 5


class SaleStockShortage(UserError):
    pass


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    branch_free_qty = fields.Float(
        string='Disponible en almacén', digits='Product Unit',
        compute='_compute_branch_free_qty',
        help='Existencia sin reservar en el almacén de la cotización o pedido, en la unidad de la línea.',
    )

    @api.depends('product_id.free_qty', 'product_uom_id', 'order_id.warehouse_id', 'order_id.company_id')
    def _compute_branch_free_qty(self):
        for line in self:
            line.branch_free_qty = 0
            warehouse = line.order_id.warehouse_id
            if line.display_type or not line.product_id.is_storable or not warehouse or not line.product_uom_id:
                continue
            product = line.product_id.with_company(line.order_id.company_id).with_context(warehouse_id=warehouse.id)
            line.branch_free_qty = product.uom_id._compute_quantity(product.free_qty, line.product_uom_id)


class SaleOrder(models.Model):
    _inherit = "sale.order"

    quotation_ref = fields.Char(
        string="Referencia",
        tracking=True,
        copy=True,
        index=True,
        help="Referencia interna del concepto, proyecto u obra cotizada",
    )
    promo_available_line_count = fields.Integer(
        string='Líneas con promoción disponible',
        compute='_compute_promo_available_line_count',
    )
    order_promo_reward_id = fields.Many2one(
        comodel_name='loyalty.reward',
        string='Promoción de pedido',
        copy=False,
        ondelete='set null',
    )
    # Solo para la vista: el bloqueo de Ajustes no se aplica en el servidor.
    price_unit_edit_locked = fields.Boolean(compute='_compute_edit_locked')
    discount_edit_locked = fields.Boolean(compute='_compute_edit_locked')
    amount_discount = fields.Monetary(
        string='Descuento total',
        compute='_compute_amount_discount',
        currency_field='currency_id',
    )
    amount_before_discount = fields.Monetary(
        string='Importe antes de descuento',
        compute='_compute_amount_before_discount',
        currency_field='currency_id',
    )
    amount_promotion = fields.Monetary(string='Promociones', compute='_compute_amount_promotion')

    @api.depends('order_line.discount_amount', 'order_line.product_type', 'order_line.reward_id',
                 'order_line.promo_reward_id', 'order_line.pricing_rule_type', 'order_line.price_subtotal',
                 'order_line.price_unit', 'order_line.product_uom_qty', 'currency_id')
    def _compute_amount_promotion(self):
        for order in self:
            amount = 0
            for line in order.order_line.filtered(lambda line: line.product_type != 'combo'):
                if line.reward_id:
                    reward_amount = -line.price_subtotal if line.price_subtotal < 0 else -line.price_unit * line.product_uom_qty
                    amount += max(reward_amount, 0)
                elif line.promo_reward_id or line.pricing_rule_type == 'promo':
                    amount += line.discount_amount
            order.amount_promotion = order.currency_id.round(amount) if order.currency_id else amount

    @api.depends('order_line.discount_amount', 'order_line.product_type', 'order_line.reward_id', 'order_line.price_subtotal', 'order_line.price_unit')
    def _compute_amount_discount(self):
        for order in self:
            # El paquete de combo solo repite lo que ya suman sus productos.
            lines = order.order_line.filtered(lambda line: line.product_type != 'combo')
            standard_lines = lines.filtered(lambda line: not line.reward_id)
            fixed_reward_lines = lines.filtered(
                lambda line: line.reward_id and (line.price_subtotal < 0 or line.price_unit < 0)
            )
            order.amount_discount = (
                sum(standard_lines.mapped('discount_amount'))
                + sum(-line.price_subtotal if line.price_subtotal < 0 else -line.price_unit * line.product_uom_qty for line in fixed_reward_lines)
            )

    @api.depends('amount_untaxed', 'amount_discount', 'currency_id')
    def _compute_amount_before_discount(self):
        # No se usa `amount_undiscounted`: no redondea por línea y podría no cuadrar con el descuento mostrado.
        for order in self:
            amount = order.amount_untaxed + order.amount_discount
            order.amount_before_discount = order.currency_id.round(amount) if order.currency_id else amount

    @api.depends('company_id')
    @api.depends_context('uid')
    def _compute_edit_locked(self):
        for order in self:
            rights = self.env.user._get_sale_edit_rights(order.company_id)
            order.price_unit_edit_locked = not rights['price']
            order.discount_edit_locked = not rights['discount']

    @api.model_create_multi
    def create(self, vals_list):
        opportunity_ids = {
            vals.get('opportunity_id', self.env.context.get('default_opportunity_id')) for vals in vals_list
        } - {False, None}
        opportunities = self.env['crm.lead'].browse(sorted(opportunity_ids))
        with self.env.cr.savepoint():
            opportunities._lock_quotation_customer()
            opportunities._check_can_create_quotation()
            orders = super().create(vals_list)
            orders._sync_quotation_customer()
        for order in orders:
            order._sync_opportunity_stage()
        return orders

    def _sync_quotation_customer(self):
        for order in self.filtered('opportunity_id'):
            opportunity = order.opportunity_id
            opportunity._check_quotation_customer(order.partner_id)
            if not opportunity.partner_id:
                opportunity.partner_id = order.partner_id
            elif opportunity.partner_id != order.partner_id:
                raise ValidationError(_('El cliente de la cotización o pedido debe coincidir con el de la oportunidad.'))

    def write(self, vals):
        if vals.get('opportunity_id'):
            self.env['crm.lead'].browse(vals['opportunity_id'])._check_can_create_quotation()
        if 'partner_id' in vals:
            self = self.with_context(force_price_recomputation=True)
        # Cambio de tarifa o de cliente (y con ellos de moneda) por código, RPC, importación o el
        # formulario: tras el write `_origin` ya trae la moneda nueva, así que las líneas que la
        # tarifa no recalcula se convierten aquí desde la anterior. El precio fijo congelado
        # también, salvo con recálculo forzado (cambio de cliente), que reaplica la regla vigente.
        force = self.env.context.get('force_price_recomputation')
        previous_prices = {}
        previous_packages = {}
        previous_currencies = {}
        if 'pricelist_id' in vals or 'partner_id' in vals:
            previous_currencies = {line: line.currency_id for line in self.order_line}
            frozen = self.order_line.filtered(
                lambda line: not force and line.pricing_rule_type == 'fixed_price' and not line.qty_invoiced
            )
            # Un combo de precio fijo congela su precio en el paquete (`combo_package_price`) y sus
            # productos lo reparten: se convierte el paquete y se reparte otra vez, no producto a producto.
            packages = frozen.filtered(lambda line: line.product_type == 'combo')
            previous_prices = {
                line: (line.currency_id, line.product_uom_id, line.price_unit, line.technical_price_unit)
                for line in self.order_line
                if line._keeps_price_on_currency_change()
                or (line in frozen and line not in packages and not line.combo_item_id)
            }
            previous_packages = {
                line: (line.currency_id, line.combo_package_price)
                for line in packages
            }
        if vals.keys() & {'opportunity_id', 'partner_id'}:
            opportunities = self.opportunity_id | self.env['crm.lead'].browse(vals.get('opportunity_id'))
            with self.env.cr.savepoint():
                opportunities._lock_quotation_customer()
                res = super().write(vals)
                self._sync_quotation_customer()
        else:
            res = super().write(vals)
        for order in self:
            if 'opportunity_id' in vals:
                order._sync_opportunity_stage()
            if 'partner_id' in vals and order.state in ('draft', 'sent'):
                # El core solo reasigna pricelist_id automáticamente en draft:
                # si no se pasa pricelist_id explícito al cambiar cliente en 'sent', se asigna la tarifa del cliente.
                if 'pricelist_id' not in vals:
                    pricelist = order.with_company(order.company_id).partner_id.property_product_pricelist
                    if pricelist and pricelist != order.pricelist_id:
                        order.pricelist_id = pricelist
                order._recompute_pricing_rules()
            if vals.get('state') == 'sale' and order.state == 'sale':
                order._cancel_sibling_quotations()
                order._advance_opportunity_to_closed()
                if order.opportunity_id:
                    order._schedule_confirm_quotation_activity()
        for line, (old_currency, old_uom, old_price, old_technical) in previous_prices.items():
            if not line.exists() or line.currency_id == old_currency:
                continue
            fixed_price = line.pricing_rule_type == 'fixed_price'
            if fixed_price and old_uom and old_uom != line.product_uom_id:
                # Un cambio de UdM en el mismo guardado ya convirtió el precio fijo a la UdM nueva
                # dentro del super(), pero no de moneda: se compara contra el capturado en esa UdM.
                old_price = old_uom._compute_price(old_price, line.product_uom_id)
                old_technical = old_uom._compute_price(old_technical, line.product_uom_id)
            # Precio ya recalculado o convertido (p. ej. enviado por el formulario).
            if old_currency.compare_amounts(line.price_unit, old_price):
                continue
            technical = line._convert_price_currency(old_technical, old_currency)
            line.with_context(skip_manual_discount_breakdown=True).write({
                # Precio fijo: ambos campos salen del valor sin redondear. Si difieren, el siguiente
                # cambio de tarifa en el formulario toma la línea por precio manual y no la convierte.
                'price_unit': (
                    technical if fixed_price
                    else line._convert_price_currency(old_price, old_currency)
                ),
                'technical_price_unit': technical,
            })
        for package, (old_currency, old_price) in previous_packages.items():
            if not package.exists() or package.currency_id == old_currency:
                continue
            if old_currency.compare_amounts(package.combo_package_price, old_price):
                continue
            package.combo_package_price = package._convert_price_currency(old_price, old_currency)
            package._get_linked_lines().filtered('combo_item_id')._reset_price_unit()
        self.order_line.filtered(
            lambda line: line in previous_currencies and previous_currencies[line] != line.currency_id
        )._capture_original_price()
        if vals.keys() & {'order_line', 'partner_id', 'pricelist_id'}:
            if not self.env.context.get('in_loyalty_update') and not self.env.context.get('gift_reevaluation'):
                self._reevaluate_line_promotions()
                # El core solo reevalúa los regalos al confirmar o con «Promociones».
                for order in self.filtered(
                    lambda order: order.state in ('draft', 'sent') and order._gift_reward_lines()
                ):
                    order.with_context(gift_reevaluation=True, in_loyalty_update=True)._update_programs_and_rewards()
        return res

    @api.onchange('partner_id')
    def _onchange_partner_id_entintados_rules(self):
        for order in self:
            if not order.partner_id or order.state not in ('draft', 'sent'):
                continue
            if order.partner_id.property_product_pricelist:
                order.pricelist_id = order.partner_id.property_product_pricelist
            order._recompute_pricing_rules()
            order.show_update_pricelist = False

    @api.onchange('order_line')
    def _onchange_order_line(self):
        # El core copia el `discount` del paquete a sus productos; el badge del acuerdo también.
        res = super()._onchange_order_line()
        self.order_line.filtered('combo_item_id')._sync_combo_package_agreement()
        return res

    def _recompute_prices(self):
        # "Actualizar precios": el core pone discount = 0 y llama a _compute_discount() sin forzar;
        # forzado, se reaplica el acuerdo vigente en vez de releer ese 0 como acuerdo congelado.
        # Ese discount = 0 tampoco es un descuento manual, y el manual previo se restaura después.
        # Los productos de un combo no: copian el descuento de su paquete al restaurarlo.
        manual_lines = self.order_line.filtered(
            lambda line: line.pricing_rule_type == 'manual' and not line.combo_item_id
        )
        manual_discounts = {line: line.discount for line in manual_lines}
        promo_discounts = {line: line.discount for line in self.order_line.filtered('promo_reward_id')}
        res = super(SaleOrder, self.with_context(
            force_price_recomputation=True, skip_manual_discount_breakdown=True,
        ))._recompute_prices()
        for line, discount in manual_discounts.items():
            if line.pricing_rule_type == 'manual' and line.discount != discount:
                line.with_context(skip_manual_discount_breakdown=True).write({
                    'discount': discount,
                    **line._manual_discount_values(discount),
                })
        # Igual que el manual: el core ya puso `discount = 0` antes de recalcular.
        for line, discount in promo_discounts.items():
            if line.promo_reward_id and line.discount != discount:
                line._promotion_writer().write({
                    'discount': discount,
                    'technical_discount': discount,
                })
        self._reprice_tints()
        self._reevaluate_line_promotions()
        return res

    def _recompute_pricing_rules(self):
        for order in self:
            lines_to_update = order.order_line.filtered(
                lambda l: l.product_id
                and not l.display_type
                and not l.is_reward_line
            )
            if lines_to_update:
                # Como `_recompute_prices` del core: la regla de tarifa en caché puede ser la de la
                # tarifa anterior (`pricelist_item_id` no depende de la tarifa del pedido).
                lines_to_update.invalidate_recordset(['pricelist_item_id'])
                lines_to_update = lines_to_update.with_context(force_price_recomputation=True)
                lines_to_update._reset_price_unit()
                lines_to_update._compute_price_unit()
                lines_to_update._compute_discount()
            order._reprice_tints()

    def _sync_opportunity_stage(self):
        """Al crear/vincular una cotización, mueve la oportunidad a la etapa de Cotización."""
        for order in self:
            if not order.opportunity_id:
                continue
            quotation_stage = self.env['crm.stage'].search([('stage_type', '=', 'quotation')], limit=1)
            if not quotation_stage:
                continue
            lead = order.opportunity_id
            
            if not lead.expected_revenue and order.amount_total:
                lead.with_context(skip_stage_sequence_check=True).write({
                    'expected_revenue': order.amount_total
                })
                
            order._schedule_create_quotation_activity()
            
            if lead.stage_id.id == quotation_stage.id:
                continue
            ordered_stages = self.env['crm.stage'].search([], order='sequence, id')
            stage_ids = ordered_stages.ids
            if lead.stage_id.id not in stage_ids:
                continue
            current_index = stage_ids.index(lead.stage_id.id)
            quotation_index = stage_ids.index(quotation_stage.id)
            # Solo avanza si la oportunidad todavía no ha llegado (o pasado) a Cotización
            if current_index < quotation_index:
                lead.with_context(skip_stage_sequence_check=True).write({
                    'stage_id': quotation_stage.id
                })

    def _cancel_sibling_quotations(self):
        """Al confirmar una cotización, cancela las demás de la misma oportunidad."""
        for order in self:
            if not order.opportunity_id:
                continue
            siblings = self.env['sale.order'].search([
                ('opportunity_id', '=', order.opportunity_id.id),
                ('id', '!=', order.id),
                ('state', 'not in', ['sale', 'cancel']),
            ])
            if siblings:
                siblings.action_cancel()
            
    def _advance_opportunity_to_closed(self):
        """Al confirmar la venta, mueve la oportunidad a la etapa de Venta Cerrada."""
        for order in self:
            if not order.opportunity_id:
                continue
            closed_stage = self.env['crm.stage'].search([('stage_type', '=', 'closed')], limit=1)
            if not closed_stage:
                continue
            lead = order.opportunity_id
            if lead.stage_id.id == closed_stage.id:
                continue
            lead.with_context(skip_stage_sequence_check=True).write({
                'stage_id': closed_stage.id
            })

    def _schedule_create_quotation_activity(self):
        """Registra la creación de la cotización como actividad ya realizada (permite duplicados)."""
        self._log_quotation_activity(CREATE_QUOTATION_ACTIVITY_XMLID, _('Se creó la cotización %s.') % self.name)

    def _schedule_confirm_quotation_activity(self):
        """Registra la confirmación de venta como actividad ya realizada."""
        self._log_quotation_activity(CONFIRM_QUOTATION_ACTIVITY_XMLID, _('Se confirmó la orden de venta %s.') % self.name)

    def _log_quotation_activity(self, activity_xmlid, note):
        """Agenda la actividad en la cotización a nombre del vendedor y la marca como hecha."""
        self.ensure_one()
        activity_type = self.env.ref(activity_xmlid, raise_if_not_found=False)
        if not activity_type:
            return
        activity = self.activity_schedule(
            activity_type_id=activity_type.id,
            user_id=self.opportunity_id.user_id.id or self.env.uid,
            note=note,
        )
        if activity:
            activity.action_feedback(feedback=note)

    def _get_no_effect_on_threshold_lines(self):
        lines = super()._get_no_effect_on_threshold_lines()
        if self.env.context.get('exclude_protected_discount_lines'):
            protected = self.order_line.filtered(
                lambda l: l.pricing_rule_type == 'fixed_price'
                or l.product_id.tint_role == 'colorant'
            )
            return lines | protected
        return lines

    def _get_reward_values_discount(self, reward, coupon, **kwargs):
        # Línea de recompensa del core, salvo sobre precios fijos y colorantes. Las tarjetas de
        # regalo y eWallet son un medio de pago: cubren el total del pedido.
        order = self
        if not reward.program_id.is_payment_program:
            order = self.with_context(exclude_protected_discount_lines=True)
        return super(SaleOrder, order)._get_reward_values_discount(reward, coupon, **kwargs)

    def _get_reward_values_product(self, reward, coupon, product=None, **kwargs):
        # Línea de recompensa del core, en su propia línea aunque el producto ya esté en el pedido.
        # Solo el regalo de una promoción lleva la insignia: en los demás programas no lo es.
        values_list = super()._get_reward_values_product(reward, coupon, product=product, **kwargs)
        if reward.program_id.program_type != 'promotion':
            return values_list
        for values in values_list:
            values.update({
                'pricing_rule_type': 'promo',
                'pricing_rule_origin': format_origin_badge(reward.program_id.name, 'Regalo'),
                'pricing_rule_id': False,
            })
        return values_list

    def _get_claimable_rewards(self, forced_coupons=None):
        # Las promociones por línea se eligen en su propio wizard, no consumen puntos del cupón.
        result = super()._get_claimable_rewards(forced_coupons=forced_coupons)
        for coupon, rewards in list(result.items()):
            result[coupon] = rewards.filtered(lambda reward: not reward._is_line_promotion())
            if not result[coupon]:
                result.pop(coupon)
        return result

    @api.depends('order_line.promo_available_count')
    def _compute_promo_available_line_count(self):
        for order in self:
            order.promo_available_line_count = len(order.order_line.filtered('promo_available_count'))

    def _get_line_promotion_points(self, program):
        """Puntos que el pedido genera en `program`, o `None` si no cumple ninguna de sus reglas.

        Reproduce `_program_check_compute_points` del core, salvo el mínimo: una línea en promoción
        cuenta sin ese descuento. Solo aplica a programas de pedido actual, sin puntos divididos.
        Cada línea aporta según `_promotion_line_weight`: un entintado puede aportar solo la parte
        de su base o, con una regla de entintado, su importe completo.
        """
        self.ensure_one()
        lines = self.order_line.filtered(lambda line: not line.combo_item_id)
        products = self.order_line.product_id
        products_per_rule = program._get_valid_products(products)
        points = None
        precision = self.currency_id.decimal_places or 2
        # Los importes no dependen de la regla: se calculan una vez por línea con precio.
        threshold_amounts = {
            price_line: price_line._get_line_promotion_threshold_amounts()
            for price_line in lines._get_lines_with_price_batch()
        }
        for rule in program.rule_ids:
            if rule.mode == 'with_code' and rule not in self.code_enabled_rule_ids:
                continue
            rule_products = products_per_rule.get(rule, products.browse())
            if not rule_products and not rule.tint_target:
                continue
            # El mismo criterio que la caja: `any_product` de pos_loyalty.
            has_product_filter = not rule.tint_target and not rule.any_product
            untaxed = taxed = qty = 0.0
            matched = False
            for line in lines:
                counts, factor = rule._promotion_line_weight(line, rule_products, has_product_filter)
                if not counts:
                    continue
                matched = True
                if line.product_id and not line.reward_id:
                    qty += line.product_uom_qty
                # Las recompensas automáticas y las del propio programa no cuentan para su mínimo.
                if line.reward_id.reward_type == 'discount' and (
                    line.reward_id.program_id.trigger == 'auto' or line.reward_id.program_id == program
                ):
                    continue
                for price_line in line._get_lines_with_price():
                    amount_untaxed, amount_taxed = threshold_amounts[price_line]
                    untaxed += amount_untaxed * factor
                    taxed += amount_taxed * factor
            if rule.tint_target and not matched:
                continue
            untaxed = float_round(untaxed, precision_digits=precision)
            taxed = float_round(taxed, precision_digits=precision)
            minimum = rule._compute_amount(self.currency_id)
            if minimum > (taxed if rule.minimum_amount_tax_mode == 'incl' else untaxed):
                continue
            if qty < rule.minimum_qty:
                continue
            points = points or 0.0
            if rule.reward_point_mode == 'order':
                points += rule.reward_point_amount
            elif rule.reward_point_mode == 'unit':
                points += rule.reward_point_amount * qty
            elif rule.reward_point_mode == 'money':
                points += float_round(rule.reward_point_amount * taxed, precision_digits=2, rounding_method='DOWN')
        return points

    @api.constrains('order_promo_reward_id')
    def _check_order_promotion(self):
        for order in self.filtered('order_promo_reward_id'):
            reward = order.order_promo_reward_id
            if not reward._is_line_promotion() or reward.discount_applicability != 'order':
                raise ValidationError(_(
                    "La recompensa «%(reward)s» no es una promoción de pedido.",
                    reward=reward.display_name,
                ))

    def _get_available_promotion_rewards(self):
        """Recompensas por línea cuyo programa cumple sus condiciones en el pedido."""
        self.ensure_one()
        rewards = self.env['loyalty.reward']
        applied_programs = (
            self.order_line.promo_reward_id.program_id
            | self.order_line.reward_id.program_id
            | self.order_promo_reward_id.program_id
        )
        programs = self.env['loyalty.program'].search([
            *self._get_program_domain(),
            ('program_type', 'in', LINE_PROMOTION_PROGRAM_TYPES),
        ])
        for program in programs:
            if program.limit_usage and program.total_order_count >= program.max_usage and program not in applied_programs:
                continue
            points = self._get_line_promotion_points(program)
            if points is None:
                continue
            rewards |= program.reward_ids.filtered(
                lambda reward: reward._is_line_promotion() and points >= reward.required_points
            )
        return rewards

    def _get_order_promotion_rewards(self):
        """Promociones de pedido disponibles, sin depender de una línea concreta."""
        return self._get_available_promotion_rewards().filtered(
            lambda reward: reward.discount_applicability == 'order'
        )

    def _get_line_promotion_rewards(self):
        """Recompensas que cada línea del pedido puede elegir: {línea: loyalty.reward}."""
        self.ensure_one()
        no_reward = self.env['loyalty.reward']
        result = {line: no_reward for line in self.order_line}
        eligible_lines = self.order_line.filtered(lambda line: line._admits_line_promotion())
        if not eligible_lines:
            return result
        rewards = self._get_available_promotion_rewards()
        if self.order_promo_reward_id:
            # La promoción de pedido es de todo o nada: no convive con la de un producto.
            rewards = rewards.filtered(lambda reward: reward.discount_applicability == 'order')
        for reward in rewards:
            # El dominio se evalúa una vez por recompensa; el entintado se evalúa por línea.
            products = None
            if reward.discount_applicability == 'specific' and not reward.tint_target:
                products = eligible_lines.product_id.filtered_domain(reward._get_discount_product_domain())
            for line in eligible_lines:
                if reward._promotion_line_kind(line, covered_products=products):
                    result[line] |= reward
        return result

    def _set_order_promotion(self, reward):
        """Activa `reward` como promoción de pedido: todas las líneas elegibles la reciben y
        pierden su acuerdo, su descuento manual o la promoción de su producto."""
        self.ensure_one()
        if self.order_promo_reward_id != reward:
            self.order_promo_reward_id = reward
        return self._apply_order_promotion_to_lines()

    def _apply_order_promotion_to_lines(self):
        """Aplica la promoción de pedido a las líneas elegibles que aún no la tienen. Devuelve las
        líneas que cambiaron."""
        changed = self.env['sale.order.line']
        for order in self:
            reward = order.order_promo_reward_id
            if not reward:
                continue
            available = order._get_line_promotion_rewards()
            lines = order.order_line.filtered(
                lambda line: line.promo_reward_id != reward and reward in available[line]
            )
            if lines:
                # Ya se filtraron con la disponibilidad recién calculada.
                lines._write_line_promotion(reward)
                changed |= lines
        return changed

    def _remove_order_promotion(self):
        """Quita la promoción de pedido de todas las líneas, que vuelven a su acuerdo."""
        for order in self:
            reward = order.order_promo_reward_id
            if reward:
                order.order_line.filtered(lambda line: line.promo_reward_id == reward)._drop_line_promotion()
        self._clear_order_promotion()

    def _clear_order_promotion(self):
        """Vacía la promoción de pedido."""
        self.write({'order_promo_reward_id': False})

    def _is_promotion_reward_current(self, reward):
        self.ensure_one()
        return reward.active and bool(reward.program_id.filtered_domain(self._get_program_domain()))

    def _get_line_promotion_loss_reason(self, line, reward):
        self.ensure_one()
        if self._is_promotion_reward_current(reward):
            if not line._admits_line_promotion():
                return _("la línea ya no la admite")
            if reward.discount_applicability == 'specific' and not reward._promotion_line_kind(line):
                if reward.tint_target:
                    return _("el entintado ya no la admite")
                return _("el producto ya no la admite")
        return self._get_order_promotion_loss_reason(reward)

    def _reevaluate_line_promotions(self):
        """Quita las promociones que ya no proceden, actualiza el % de las vigentes y extiende la
        promoción de pedido a las líneas que pueden recibirla."""
        digits = self.env['decimal.precision'].precision_get('Discount')
        for order in self.filtered(lambda order: order.state in ('draft', 'sent')):
            orphaned = order.order_line.filtered(
                lambda l: not l.promo_reward_id and not l.combo_item_id and l.pricing_rule_type == 'promo'
            )
            if orphaned:
                orphaned._drop_line_promotion()
            notices = []
            order_reward = order.order_promo_reward_id
            if order_reward and order_reward not in order._get_order_promotion_rewards():
                reason = order._get_order_promotion_loss_reason(order_reward)
                order._remove_order_promotion()
                notices.append({
                    'title': _("Promoción de pedido retirada: %s", order.name),
                    'message': _(
                        "El pedido dejó la promoción %(program)s: %(reason)s. Sus líneas volvieron a su acuerdo.",
                        program=order_reward.program_id.name,
                        reason=reason,
                    ),
                    'line_id': False,
                    'action_type': 'order_promo_loss',
                })
            promo_lines = order.order_line.filtered('promo_reward_id')
            # Al volver al acuerdo, una línea puede dejar a otro programa debajo de su mínimo.
            while promo_lines:
                available = order._get_line_promotion_rewards()
                lost_lines = promo_lines.filtered(lambda line: line.promo_reward_id not in available[line])
                if not lost_lines:
                    break
                for line in lost_lines:
                    reward = line.promo_reward_id
                    reason = order._get_line_promotion_loss_reason(line, reward)
                    line._drop_line_promotion()
                    notices.append({
                        'title': _("Promoción retirada: %s", line.product_id.display_name),
                        'message': _(
                            "La línea %(product)s dejó la promoción %(program)s: %(reason)s. Volvió a %(origin)s.",
                            product=line.product_id.display_name,
                            program=reward.program_id.name,
                            reason=reason,
                            origin=line.pricing_rule_origin or _("sin descuento"),
                        ),
                        'line_id': line.id,
                        'action_type': 'loss',
                    })
                promo_lines -= lost_lines
            for line in promo_lines:
                reward = line.promo_reward_id
                values = line._line_promotion_values(reward)
                discount_changed = float_compare(line.discount, values['discount'], precision_digits=digits)
                if discount_changed:
                    notices.append({
                        'title': _("Promoción actualizada: %s", line.product_id.display_name),
                        'message': _(
                            "La línea %(product)s cambió su promoción %(program)s a %(discount)s %%.",
                            product=line.product_id.display_name,
                            program=reward.program_id.name,
                            discount=values['discount'],
                        ),
                        'line_id': line.id,
                        'action_type': 'update',
                    })
                if discount_changed or line.pricing_rule_origin != values['pricing_rule_origin']:
                    line._promotion_writer().write(values)
            order._apply_order_promotion_to_lines()
            order._notify_promotion_changes(notices)

    def _get_order_promotion_loss_reason(self, reward):
        self.ensure_one()
        if not self._is_promotion_reward_current(reward):
            return _("ya no está vigente")
        return _("el pedido ya no cumple la condición")

    def _normalize_promotion_notice(self, notice):
        if isinstance(notice, dict):
            return notice
        return {
            'title': _("Promociones de %s", self.name),
            'message': str(notice),
            'line_id': False,
            'action_type': 'general',
        }

    def _notify_promotion_changes(self, notices):
        self.ensure_one()
        if not notices:
            return
        normalized = [self._normalize_promotion_notice(n) for n in notices]
        if len(normalized) <= PROMOTION_NOTIFICATION_THRESHOLD:
            for item in normalized:
                self.message_post(body=item['message'])
                self.env.user._bus_send('simple_notification', {
                    'type': 'warning',
                    'title': item['title'],
                    'message': item['message'],
                    'sticky': True,
                })
        else:
            body = Markup('<p>%s</p><ul>%s</ul>') % (
                _("Se actualizaron o retiraron promociones en %(count)s líneas:", count=len(normalized)),
                Markup('').join(Markup('<li>%s</li>') % n['message'] for n in normalized),
            )
            self.message_post(body=body)
            self.env.user._bus_send('simple_notification', {
                'type': 'warning',
                'title': _("Promociones de %s", self.name),
                'message': _("Se actualizaron o retiraron promociones en %s líneas del pedido.", len(normalized)),
                'sticky': True,
            })

    def _gift_reward_lines(self):
        return self.order_line.filtered(lambda line: line.reward_id.reward_type == 'product')

    def _program_check_compute_points(self, programs):
        # El core evalúa el umbral mínimo usando el neto de la línea. Para líneas con promoción
        # por línea, se evalúa el importe antes de dicha promoción para que la validación
        # de compra mínima se comporte de manera consistente independientemente del orden de aplicación.
        lines_with_promo = self.order_line.filtered('promo_reward_id')
        if not lines_with_promo:
            return super()._program_check_compute_points(programs)
        saved = {}
        for line in lines_with_promo:
            untaxed, taxed = line._get_line_promotion_threshold_amounts()
            saved[line] = (line.price_subtotal, line.price_total, line.price_tax)
            line.price_subtotal = untaxed
            line.price_total = taxed
            line.price_tax = taxed - untaxed
        try:
            return super()._program_check_compute_points(programs)
        finally:
            for line, (subtotal, total, tax) in saved.items():
                line.price_subtotal = subtotal
                line.price_total = total
                line.price_tax = tax

    def _update_programs_and_rewards(self):
        # Restaurar % de promociones antes de que el core evalúe puntos y recompensas
        for line in self.order_line.filtered('promo_reward_id'):
            discount = line.promo_reward_id._promotion_line_discount(line)
            if discount and line.discount != discount:
                line._promotion_writer().write({'discount': discount, 'technical_discount': discount})
        # El core puede reescribir o recrear las líneas de regalo: se compara por recompensa.
        gifts_before = defaultdict(lambda: self.env['product.product'])
        for line in self._gift_reward_lines():
            gifts_before[line.reward_id] |= line.product_id
        # El core reescribe `order_line` a mitad del recorrido: sin el contexto, `write` lanzaría
        # otra reevaluación dentro de esta y la exterior borraría las promociones y recompensas siguientes.
        res = super(SaleOrder, self.with_context(gift_reevaluation=True, in_loyalty_update=True))._update_programs_and_rewards()
        # El core pone el precio de las recompensas en 0 y reescribe el regalo sin precio: con la
        # misma cantidad no se recalcula, y el regalo quedaría a 0 con su 100 %.
        gifts = self._gift_reward_lines()
        gifts.with_context(force_price_recomputation=True)._compute_price_unit()
        remaining_rewards = gifts.reward_id
        self._notify_promotion_changes([
            {
                'title': _("Regalo retirado: %s", product.display_name),
                'message': _(
                    "Se retiró el regalo %(product)s de la promoción %(program)s: ya no se cumple la condición.",
                    product=product.display_name,
                    program=reward.program_id.name,
                ),
                'line_id': False,
                'action_type': 'gift_removal',
            }
            for reward, products in gifts_before.items() if reward not in remaining_rewards
            for product in products
        ])
        self._reevaluate_line_promotions()
        return res

    def _apply_best_line_promotions(self):
        """«Promociones»: si hay una promoción de pedido disponible, activa la de mayor % en todas
        las líneas. Si no, aplica a cada línea la promoción de mayor % efectivo sobre la línea, solo
        si supera su descuento actual. Devuelve las líneas que cambiaron."""
        self.ensure_one()
        candidate = self._get_order_promotion_rewards()._sorted_by_line_promotion_discount()[:1]
        if candidate:
            changed = self._set_order_promotion(candidate)
        else:
            digits = self.env['decimal.precision'].precision_get('Discount')
            lines_by_reward = defaultdict(lambda: self.env['sale.order.line'])
            for line, rewards in self._get_line_promotion_rewards().items():
                best = rewards.filtered(
                    lambda reward: reward.discount_applicability == 'specific'
                )._sorted_by_line_promotion_discount(line)[:1]
                if best and best != line.promo_reward_id and float_compare(
                    best._promotion_line_discount(line), line.discount, precision_digits=digits
                ) > 0:
                    lines_by_reward[best] |= line
            for reward, lines in lines_by_reward.items():
                lines._apply_line_promotion(reward)
            changed = self.env['sale.order.line'].union(*lines_by_reward.values())
        self._reevaluate_line_promotions()
        return changed

    def _update_order_line_info(self, product_id, quantity, **kwargs):
        # El Catálogo escribe o borra la línea sin pasar por `write`: se reevalúa como al guardar.
        res = super()._update_order_line_info(product_id, quantity, **kwargs)
        if self.state not in ('draft', 'sent'):
            return res
        self._reevaluate_line_promotions()
        if self._gift_reward_lines():
            self._update_programs_and_rewards()
        # El core calculó el precio de la tarjeta antes de reevaluar.
        section_id = kwargs.get('section_id', False)
        line = self.order_line.filtered(
            lambda line: line.product_id.id == product_id and line.get_parent_section_line().id == section_id
        )
        return line._get_discounted_price() if len(line) == 1 else res

    def action_open_reward_wizard(self):
        # «Promociones»: aplica en bloque las promociones por línea que mejoran el descuento y
        # después ofrece las demás recompensas en el wizard nativo.
        self.ensure_one()
        if self.state not in ('draft', 'sent'):
            return super().action_open_reward_wizard()
        self._update_programs_and_rewards()
        if not any(self._get_line_promotion_rewards().values()):
            return super().action_open_reward_wizard()
        changed = self._apply_best_line_promotions()
        if self._get_claimable_rewards():
            action = self.env['ir.actions.actions']._for_xml_id('sale_loyalty.sale_loyalty_reward_wizard_action')
            action['context'] = {'active_id': self.id}
            return action
        if changed:
            message = _("Se aplicó la mejor promoción en %s línea(s).", len(changed))
        else:
            message = _("Ninguna promoción mejora el descuento actual de las líneas.")
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success' if changed else 'info',
                'title': _("Promociones"),
                'message': message,
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def action_confirm(self):
        result = True
        for order in self:
            try:
                if order._has_pending_pos_delivery():
                    raise SaleStockShortage(_('La entrega está pendiente en el Punto de Venta.'))
                order._check_stock_availability()
            except SaleStockShortage:
                order.delivery_waiting_stock = True
                result = super(SaleOrder, order.with_context(skip_procurement=True)).action_confirm()
                if order.state == 'sale' and not order._has_pending_pos_delivery():
                    availability = order._request_waiting_delivery_stock()
                    if len(self) == 1:
                        result = availability
            else:
                if order.delivery_waiting_stock:
                    order.delivery_waiting_stock = False
                result = super(SaleOrder, order).action_confirm()
        return result

    def _has_pending_pos_delivery(self):
        return any(ticket.stock_delivery_status == 'waiting' and ticket.state != 'cancel'
                   for ticket in self.sudo().order_line.pos_order_line_ids.order_id)

    def action_view_crm_opportunity(self):
        self.ensure_one()
        self.check_access('read')
        opportunity = self.opportunity_id
        if not opportunity:
            return False
        opportunity.check_access('read')
        return opportunity.get_formview_action()

    def _check_stock_availability(self):
        for order in self:
            insufficient_lines = []
            quantities = {}
            for line in order.order_lines_for_stock_check():
                pending = max(line.product_uom_qty - line.qty_delivered, 0)
                if pending <= 0:
                    continue
                product = line.product_id
                quantities[product] = quantities.get(product, 0) + line.product_uom_id._compute_quantity(
                    pending, product.uom_id, round=False)
            for product, quantity in quantities.items():
                available = product.with_company(order.company_id).with_context(
                    warehouse_id=order.warehouse_id.id, warehouse=order.warehouse_id.id
                ).free_qty
                if available <= 0 or product.uom_id.compare(quantity, available) > 0:
                    insufficient_lines.append(order._stock_shortage_details(product, quantity, available))
            if insufficient_lines:
                raise SaleStockShortage(_(
                    "No se puede confirmar la orden: no hay inventario suficiente "
                    "para los siguientes productos:\n\n%s"
                ) % '\n'.join(insufficient_lines))

    def _stock_shortage_details(self, product, quantity, available):
        self.ensure_one()
        details = [_('%(product)s — almacén %(warehouse)s: solicitado %(qty)s %(unit)s, disponible %(available)s %(unit)s') % {
            'product': product.display_name, 'warehouse': self.warehouse_id.display_name,
            'qty': quantity, 'unit': product.uom_id.name, 'available': available}]
        alternatives = []
        for warehouse in self.env['stock.warehouse'].search([
                ('company_id', '=', self.company_id.id), ('id', '!=', self.warehouse_id.id)], order='name, id'):
            stock = product.with_company(self.company_id).with_context(
                warehouse_id=warehouse.id, warehouse=warehouse.id).free_qty
            if product.uom_id.compare(stock, 0) > 0:
                coverage = _('cubre lo solicitado') if product.uom_id.compare(stock, quantity) >= 0 else _('disponibilidad parcial')
                alternatives.append('• %s: %s %s (%s)' % (warehouse.display_name, stock, product.uom_id.name, coverage))
        if alternatives:
            details.append(_('Disponibilidad en otras sucursales:'))
            details.extend(alternatives)
        else:
            details.append(_('Sin stock disponible en otras sucursales accesibles de esta compañía.'))
        return '\n'.join(details)

    def order_lines_for_stock_check(self):
        self.ensure_one()
        return self.order_line.filtered(
            lambda l: l.product_id.is_storable and not l.display_type
        )

    def _create_invoices(self, grouped=False, final=False, date=None):
        if self.filtered('sale_cancellation_pending'):
            raise UserError(_('Este pedido está pendiente de cancelación. Si necesitas facturar, abre una nueva orden.'))
        moves = super()._create_invoices(grouped=grouped, final=final, date=date)
        if not self.env.context.get('sale_auto_invoice_checkout'):
            moves.filtered(lambda move: move.state == 'draft' and not move._is_sale_credit_invoice()
                           and (not move.company_id.advance_risk_enabled or move.advance_source_ids)).action_post()
        return moves
