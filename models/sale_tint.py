import math

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_round, format_amount

from ..utils.origin_badge import format_origin_badge
from ..utils.pricing_selection import TINT_PRICE_ORIGINS
from ..utils.tint_label import color_label, tint_label
from .sale_order import SaleStockShortage

# An RPC context cannot impersonate an internal recipe operation.
_TINT_OPERATION = object()
_TINT_CONTROLLED_FIELDS = frozenset({
    'product_id', 'product_uom_id', 'product_uom_qty', 'price_unit', 'discount', 'name',
    'tint_snapshot', 'tint_container_qty', 'order_id', 'display_type',
})

# Campos de una línea entintada que escribe el recálculo con la tarifa y el cliente.
_TINT_REPRICED_FIELDS = _TINT_CONTROLLED_FIELDS | {
    'technical_price_unit', 'price_origin', 'price_origin_label',
    'technical_discount', 'pricing_rule_type', 'pricing_rule_origin', 'pricing_rule_id',
}


def _is_tint_containers(quantity):
    return (not isinstance(quantity, bool) and isinstance(quantity, (int, float))
            and math.isfinite(quantity) and quantity > 0 and quantity == int(quantity))


def _check_tint_containers(quantity):
    if not _is_tint_containers(quantity):
        raise ValidationError(_('Indica un número entero de envases mayor que cero.'))


def _tint_base_share(base_list_price, colorants_list_price):
    """Parte de la base en el precio de lista de un entintado; 0 con lista total 0."""
    base = base_list_price or 0.0
    total = base + (colorants_list_price or 0.0)
    return base / total if total > 0 else 0.0


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    has_tints_outside_range = fields.Boolean(compute='_compute_has_tints_outside_range')

    @api.depends('state', 'locked', 'partner_id', 'order_line.price_unit', 'order_line.tint_snapshot',
                 'order_line.presentation_price_min', 'order_line.presentation_price_max',
                 'order_line.qty_delivered', 'order_line.qty_invoiced',
                 'order_line.invoice_lines.parent_state',
                 'order_line.pos_order_line_ids.order_id.state')
    def _compute_has_tints_outside_range(self):
        for order in self:
            order.has_tints_outside_range = any(
                line.currency_id.compare_amounts(line.price_unit, line._tint_price_within_range())
                for line in order._editable_tints_for_range()
            )

    def _editable_tints_for_range(self):
        return self.order_line._tint_lines().filtered(lambda line: line._is_editable_tint())

    def action_apply_tint_price_ranges(self):
        self.check_access('write')
        self._apply_tint_price_ranges()
        return True

    def _apply_tint_price_ranges(self):
        for line in self._editable_tints_for_range():
            price = line._tint_price_within_range()
            if not line.currency_id.compare_amounts(price, line.price_unit):
                continue
            snapshot = dict(line.tint_snapshot, unit_price=price)
            chain = (snapshot.get('price_origin_chain') or snapshot.get('price_origin_label')
                     or line.price_origin_label)
            step = line.order_id._tint_range_step('min' if price > line.price_unit else 'max', price)
            snapshot.update(price_origin=line.price_origin, price_origin_chain=chain,
                            price_origin_label=' → '.join([chain, step]))
            if not line.promo_reward_id:
                snapshot['pos_discount'] = line.discount
            line.with_context(_tint_operation=_TINT_OPERATION, skip_manual_discount_breakdown=True).write({
                'tint_snapshot': snapshot,
                'price_unit': price,
                'technical_price_unit': price,
                'price_origin_label': snapshot['price_origin_label'],
            })

    @api.onchange('pricelist_id')
    def _onchange_pricelist_id_reprice_tints(self):
        self._reprice_tints()

    def write(self, vals):
        # Al cambiar el cliente o la tarifa en el formulario, el onchange ya mostró los
        # entintados recalculados; sus valores no se aceptan del cliente web y se recalculan aquí.
        # Lo mismo al cambiar los envases de un entintado: solo se acepta la cantidad.
        reprice = bool(vals.keys() & {'partner_id', 'pricelist_id'})
        if vals.get('order_line'):
            tint_ids = set(self.order_line._tint_lines().ids)
            commands = []
            for command in vals['order_line']:
                if (command[0] == 1 and command[1] in tint_ids
                        and (reprice or 'product_uom_qty' in command[2])):
                    values = {key: value for key, value in command[2].items()
                              if key not in _TINT_REPRICED_FIELDS or key == 'product_uom_qty'}
                    if not values:
                        continue
                    command = (1, command[1], values)
                commands.append(command)
            vals = dict(vals, order_line=commands)
        res = super().write(vals)
        if reprice:
            self._reprice_tints()
        return res

    def _reprice_tints(self, lines=None):
        """Recalcula los entintados editables (o solo ``lines``) con la tarifa, el cliente, la
        posición fiscal y los envases vigentes, a partir de los precios de lista guardados al
        agregarlos."""
        tints = self._editable_tints_for_range()
        if lines is not None:
            tints &= lines
        for line in tints:
            line._reprice_tint()

    def action_confirm(self):
        self._apply_tint_price_ranges()
        return super().action_confirm()

    @api.constrains('currency_id', 'company_id')
    def _check_tint_currency(self):
        for order in self:
            if any(line.tint_snapshot['currency_id'] != order.currency_id.id
                   for line in order.order_line.filtered('tint_snapshot')):
                raise ValidationError(_('Elimina los entintados y vuelve a agregarlos al cambiar la moneda.'))

    def _get_update_prices_lines(self):
        # El precio de una base entintada sale de su fórmula congelada, no de la tarifa.
        return super()._get_update_prices_lines().filtered(lambda line: not line._tint_recipe())

    def action_add_tint(self):
        self.ensure_one()
        self.check_access('write')
        if self.state not in ('draft', 'sent'):
            raise ValidationError(_('Los entintados se agregan antes de confirmar la venta.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Agregar entintado'),
            'res_model': 'sale.tint.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_order_id': self.id},
        }

    def _tint_sale_price(self, product, price, uom=None, currency=None):
        """Price in ``currency`` (company currency by default) converted to the sale UoM/currency,
        with the fiscal-position mapping."""
        self.ensure_one()
        return product._get_tax_included_unit_price(
            self.company_id, self.currency_id, self.date_order.date(), 'sale',
            product_uom=uom or product.uom_id, product_price_unit=price,
            product_currency=currency or self.company_id.currency_id, fiscal_position=self.fiscal_position_id)

    def _tint_component_price(self, product, uom=None):
        product = product.with_company(self.company_id)
        return self._tint_sale_price(product, product.lst_price, uom)

    def _tint_price_details(self, formula, base, containers=1):
        """Precio por envase de un entintado con los precios de venta de hoy."""
        self.ensure_one()
        base_list_price, colorants_list_price = self._tint_list_prices(formula, base)
        return self._tint_price_from_list(
            base, containers, base_list_price, colorants_list_price, formula.color_id)

    def _tint_list_prices(self, formula, base):
        """Precio de lista de la base y de los colorantes de la fórmula, en moneda de la
        compañía y sin impuestos ni posición fiscal."""
        self.ensure_one()
        point = self.env.ref('entintados_pdv.uom_tint_point')
        company = self.company_id
        colorants = sum(
            dose.colorant_id.uom_id._compute_price(
                dose.colorant_id.with_company(company).lst_price, point) * dose.points
            for dose in formula.line_ids)
        return base.with_company(company).lst_price, colorants

    def _tint_price_from_list(self, base, containers, base_list_price, colorants_list_price, color):
        """Precio por envase de un entintado a partir de sus precios de lista.

        Un acuerdo de precio fijo del cliente para la base y el color gana: es el precio del
        entintado, sin tarifa ni rango. Si no, la regla «Entintado» de la tarifa se aplica al precio de lista
        (base más colorantes) y el resultado se ajusta al rango de la presentación, salvo que la
        regla sea de precio fijo. Un precio fijo de la base sola reemplaza el precio de lista de
        la base en ese cálculo. El descuento del acuerdo va aparte, en el descuento de la línea.
        """
        self.ensure_one()
        company = self.company_id
        company_currency = company.currency_id
        base = base.with_company(company)
        agreement = self.partner_id.with_company(company)._get_partner_tint_rule(base, color)
        fixed = agreement['type'] == 'fixed_price'
        # El precio fijo de acuerdo está en la UdM de la base y en moneda de la compañía, como su
        # precio de lista.
        base_fixed = agreement['type'] == 'base_fixed_price'
        base_price = agreement['price'] if base_fixed else base_list_price
        colorants = colorants_list_price
        list_price = base_price + colorants
        presentation = base.product_tmpl_id._get_line_presentation_range()
        minimum = presentation.price_min
        maximum = presentation.price_max
        rule = self.env['product.pricelist.item']
        currency = company_currency
        if fixed:
            price, status = agreement['price'], 'fixed'
        else:
            price = list_price
            if self.pricelist_id:
                currency = self.pricelist_id.currency_id
                price, rule = self.pricelist_id.with_company(company)._get_tint_price(
                    base, containers, list_price, self.date_order, color)
            pricelist_price = price
            status = 'normal'
            if rule.compute_price == 'fixed':
                status = 'pricelist_fixed'
            else:
                def to_currency(amount):
                    return company_currency._convert(amount, currency, company, self.date_order, round=False)
                if minimum and price < to_currency(minimum):
                    price, status = to_currency(minimum), 'min'
                elif maximum and price > to_currency(maximum):
                    price, status = to_currency(maximum), 'max'
        return {
            'price': self._tint_sale_price(base, price, currency=currency),
            'base_price': self._tint_sale_price(base, base_price),
            'colorants_price': self._tint_sale_price(base, colorants),
            'list_price': self._tint_sale_price(base, list_price),
            'pricelist_price': (self._tint_sale_price(base, pricelist_price, currency=currency)
                                if not fixed else 0),
            'minimum': self._tint_sale_price(base, minimum) if minimum else 0,
            'maximum': self._tint_sale_price(base, maximum) if maximum else 0,
            'status': status,
            'agreement': agreement,
            'base_fixed_price': base_price if base_fixed else False,
            'pricelist_rule_id': rule.id,
            'pricelist_name': self.pricelist_id.name if rule else False,
            'pricelist_rule_name': rule.name if rule else False,
            'pricelist_label': _(
                'Precio del entintado con tarifa «%(pricelist)s» — regla «%(rule)s»',
                pricelist=self.pricelist_id.name, rule=rule.name) if rule else False,
        }

    def _tint_effective_agreement(self, rule, share):
        """Acuerdo `rule` de `_get_partner_tint_rule` como lo toma el entintado: el descuento de
        producto, línea o esquema de la base se reduce a la parte `share` de la base, con su badge
        «Base: …»; sin parte de la base no hay acuerdo. Los demás acuerdos no cambian."""
        self.ensure_one()
        if rule['scope'] != 'base' or rule['type'] != 'discount':
            return rule
        if not share:
            return dict(rule, type='none', origin_type='none', origin_label='', discount=0.0,
                        rule=False, scope=False)
        digits = self.env['decimal.precision'].precision_get('Discount')
        discount = float_round(rule['discount'] * share, precision_digits=digits)
        agreement = rule['rule']
        name = {
            'product': _('Producto'),
            'line': _('Línea %(name)s', name=agreement.line_id.name or ''),
            'scheme': _('Esquema %(name)s', name=agreement.scheme_id.name or ''),
        }[rule['origin_type']]
        return dict(rule, discount=discount, base_discount=rule['discount'], base_name=name,
                    origin_label=format_origin_badge(_('Base: %(name)s', name=name), discount))

    def _tint_price_origin(self, details):
        """Origen del precio de un entintado y la cadena de su cálculo, a partir del detalle
        de `_tint_price_from_list`.

        Devuelve `(clave de PRICE_ORIGINS, leyenda, cadena)`; la cadena es la leyenda sin el
        ajuste al rango, para volver a ajustarla con «Ajustar al rango».
        """
        self.ensure_one()

        def money(amount):
            return format_amount(self.env, amount, self.currency_id)

        if details['status'] == 'fixed':
            label = _('Precio fijo de acuerdo del entintado: %(price)s', price=money(details['price']))
            return 'tint_fixed_price', label, label
        amounts = {'base': money(details['base_price']), 'colorants': money(details['colorants_price']),
                   'total': money(details['list_price'])}
        if details.get('base_fixed_price'):
            steps = [_('Base %(base)s (precio fijo de acuerdo) + colorantes %(colorants)s = %(total)s',
                       **amounts)]
        else:
            steps = [_('Base %(base)s + colorantes %(colorants)s = %(total)s', **amounts)]
        if details['pricelist_rule_id']:
            rule = {'pricelist': details['pricelist_name'], 'rule': details['pricelist_rule_name'],
                    'price': money(details['pricelist_price'])}
            if details['status'] == 'pricelist_fixed':
                steps.append(_('Tarifa «%(pricelist)s», regla «%(rule)s» (precio fijo): %(price)s', **rule))
            else:
                steps.append(_('Tarifa «%(pricelist)s», regla «%(rule)s»: %(price)s', **rule))
        chain = ' → '.join(steps)
        if details['status'] in ('min', 'max'):
            steps.append(self._tint_range_step(details['status'], details['price']))
        key = 'tint_pricelist' if details['pricelist_rule_id'] else 'tint'
        return key, ' → '.join(steps), chain

    def _tint_range_step(self, status, price):
        """Paso de la leyenda del entintado que ajusta el precio al rango de la presentación."""
        self.ensure_one()
        price = format_amount(self.env, price, self.currency_id)
        if status == 'min':
            return _('Ajustado al mínimo de la presentación: %(price)s', price=price)
        return _('Ajustado al máximo de la presentación: %(price)s', price=price)

    def _tint_base_description(self, snapshot, separator='\n'):
        self.ensure_one()
        base = self.env['product.product'].browse(snapshot.get('base_id')).exists()
        return tint_label(base.display_name, self._tint_color_description(snapshot), separator)

    def _tint_color_description(self, snapshot):
        return color_label(snapshot.get('color_code'), snapshot.get('color_name'))

    def _check_stock_availability(self):
        result = super()._check_stock_availability()
        point = self.env.ref('entintados_pdv.uom_tint_point')
        for order in self:
            points = {}
            for line in order.order_line._tint_lines():
                pending = max(line.product_uom_qty - line.qty_delivered, 0)
                for dose in line._tint_recipe()['doses']:
                    points[dose['product_id']] = points.get(dose['product_id'], 0) + dose['points'] * pending
            products = self.env['product.product'].browse(list(points)).with_company(order.company_id).with_context(
                warehouse_id=order.warehouse_id.id, warehouse=order.warehouse_id.id)
            for product in products:
                quantity = point._compute_quantity(points[product.id], product.uom_id, round=False)
                available = product.free_qty
                if product.uom_id.compare(quantity, available) > 0:
                    raise SaleStockShortage(_('No hay suficiente colorante para el entintado:\n%s') %
                                    order._stock_shortage_details(product, quantity, available))
        return result

    def _apply_tint(self, formula, base, quantity):
        self.ensure_one()
        self.check_access('write')
        self.env['res.company']._with_locked_records(self)
        self.invalidate_recordset(['state', 'order_line'])
        if self.state not in ('draft', 'sent') or self.locked:
            raise ValidationError(_('Solo se puede agregar un entintado en una cotización sin bloquear.'))
        _check_tint_containers(quantity)
        formula.check_access('read')
        base.check_access('read')
        if (not formula.active or not formula.color_id.active or not formula.line_ids
                or not formula.fits or not base.active or not base.sale_ok or not base.is_storable
                or base.tint_role != 'base' or base.tint_base_type_id != formula.base_type_id
                or base.tint_size_id != formula.size_id
                or (base.company_id and base.company_id != self.company_id)):
            raise ValidationError(_('Selecciona una fórmula vigente y una base compatible con su tipo y presentación.'))
        point = self.env.ref('entintados_pdv.uom_tint_point')
        base_list_price, colorants_list_price = self._tint_list_prices(formula, base)
        details = self._tint_price_from_list(
            base, quantity, base_list_price, colorants_list_price, formula.color_id)
        origin, origin_label, chain = self._tint_price_origin(details)
        snapshot = {
            'name': '%s — %s — %s' % (formula.color_id.display_name, base.display_name, formula.size_id.display_name),
            'formula_id': formula.id, 'currency_id': self.currency_id.id,
            'base_id': base.id, 'unit_price': details['price'], 'list_price': details['list_price'],
            'base_list_price': base_list_price, 'colorants_list_price': colorants_list_price,
            'base_fixed_price': details['base_fixed_price'],
            'gallery_id': formula.gallery_id.id, 'color_id': formula.color_id.id,
            'pricelist_id': self.pricelist_id.id,
            'pricelist_rule_id': details['pricelist_rule_id'], 'pricelist_label': details['pricelist_label'],
            'pricelist_fixed': details['status'] == 'pricelist_fixed',
            'price_origin': origin, 'price_origin_label': origin_label, 'price_origin_chain': chain,
            'line_id': base.lines_product_id.id, 'scheme_id': base.scheme_id.id,
            'base_only': True, 'color_name': formula.color_id.name, 'color_code': formula.color_id.code,
            'size_name': formula.size_id.display_name,
            'doses': [],
        }
        for dose in formula.line_ids.sorted('sequence'):
            product = dose.colorant_id
            if (not product.active or product.tint_role != 'colorant' or not product.is_storable
                    or not product.uom_id._has_common_reference(point)
                    or (product.company_id and product.company_id != self.company_id)):
                raise ValidationError(_('Revisa el seguimiento de inventario, la unidad de medida y la compañía del colorante %s.') % product.display_name)
            snapshot['doses'].append({'product_id': product.id, 'points': dose.points,
                                      'name': product.display_name, 'unit_price': self._tint_component_price(product, point)})
        sequence = max(self.order_line.mapped('sequence') or [0]) + 10
        return self.env['sale.order.line'].with_context(_tint_operation=_TINT_OPERATION).create({
            'order_id': self.id, 'sequence': sequence, 'product_id': base.id,
            'name': self._tint_base_description(snapshot), 'product_uom_qty': quantity,
            'product_uom_id': base.uom_id.id, 'price_unit': snapshot['unit_price'],
            'tint_snapshot': snapshot, 'tint_container_qty': quantity,
            'price_origin': origin, 'price_origin_label': origin_label,
            'technical_price_unit': snapshot['unit_price'],
        }).with_env(self.env)


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    tint_snapshot = fields.Json(string='Fórmula cotizada', copy=False, readonly=True)
    tint_container_qty = fields.Float(string='Envases', copy=False, readonly=True)
    tint_display_name = fields.Char(string='Entintado', compute='_compute_tint_display_name')
    tint_color_description = fields.Char(string='Color del entintado', compute='_compute_tint_display_name')

    tint_note = fields.Char(string='Nota del entintado', compute='_compute_tint_note')

    def action_add_tint(self):
        order = self.order_id or self.env['sale.order'].browse(self.env.context.get('order_id'))
        return order.action_add_tint()

    @api.depends('tint_snapshot', 'product_id', 'product_id.name', 'product_id.default_code')
    def _compute_tint_display_name(self):
        for line in self:
            recipe = line._tint_recipe()
            is_base = recipe and line.product_id.id == recipe.get('base_id')
            line.tint_display_name = line.product_id.display_name if is_base else False
            color = line.order_id._tint_color_description(recipe) if is_base else ''
            line.tint_color_description = '+ ' + color if color else False

    @api.depends('name', 'tint_snapshot', 'product_id.display_name')
    def _compute_tint_note(self):
        for line in self:
            recipe = line._tint_recipe()
            description = line.order_id._tint_base_description(recipe) if recipe else ''
            name = line.name or ''
            line.tint_note = (name[len(description):].strip()
                              if description and name.startswith(description + '\n') else False)

    def _prepare_invoice_line(self, **optional_values):
        values = super()._prepare_invoice_line(**optional_values)
        recipe = self._tint_recipe()
        if recipe.get('base_only') and self.product_id.id == recipe.get('base_id'):
            values['name'] = self.order_id._tint_base_description(recipe, separator=' ')
        return values

    def _tint_recipe(self):
        self.ensure_one()
        return self.tint_snapshot or {}

    def _promotion_tint_target(self):
        """(base, color) del entintado para evaluar promociones, o None si la línea no es un
        entintado. El color puede venir vacío."""
        self.ensure_one()
        recipe = self._tint_recipe()
        if not recipe or not self.product_id:
            return None
        return self.product_id, self.env['tint.color'].browse(recipe.get('color_id') or []).exists()

    def _tint_base_share(self):
        """Parte de la base en el precio de lista del entintado; 1 si la línea no es un entintado."""
        self.ensure_one()
        recipe = self._tint_recipe()
        if not recipe:
            return 1.0
        return _tint_base_share(recipe.get('base_list_price'), recipe.get('colorants_list_price'))

    def _get_agreement_rule(self, product=None):
        # El acuerdo de la base con el color es el del entintado; sin él, el de la base. El
        # descuento de producto, línea o esquema de la base va solo sobre la parte de la base.
        recipe = self._tint_recipe()
        if not recipe:
            return super()._get_agreement_rule(product)
        product = product or self.product_id
        if not self._admits_partner_agreement(product):
            return {}
        color = self.env['tint.color'].browse(recipe.get('color_id') or []).exists()
        partner = self.order_id.partner_id.with_company(self.company_id)
        rule = partner._get_partner_tint_rule(product, color)
        return self.order_id._tint_effective_agreement(rule, self._tint_base_share())

    def _tint_agreement_blocks_promotion(self):
        """Precio fijo de acuerdo del entintado o de su base: la línea no admite promociones."""
        self.ensure_one()
        return self._get_agreement_rule().get('type') in ('fixed_price', 'base_fixed_price')

    def _tint_price_within_range(self):
        self.ensure_one()
        minimum, maximum = self.presentation_price_min, self.presentation_price_max
        if (not minimum and not maximum or self._tint_recipe().get('pricelist_fixed')
                or self._has_fixed_price_agreement()):
            return self.price_unit
        price = max(self.price_unit, minimum) if minimum else self.price_unit
        return min(price, maximum) if maximum else price

    def _is_regular_product_line(self):
        return not self._tint_recipe() and super()._is_regular_product_line()

    def _is_manual_discount_allowed(self):
        return not self._tint_recipe() and super()._is_manual_discount_allowed()

    def _reset_price_unit(self):
        return super(SaleOrderLine, self.filtered(lambda line: not line._tint_recipe()))._reset_price_unit()

    def _promotion_writer(self):
        # Una promoción sí reemplaza el descuento de la base entintada; teclearlo sigue prohibido.
        return super()._promotion_writer().with_context(_tint_operation=_TINT_OPERATION)

    def _tint_own_discount(self):
        """Descuento propio de la base entintada: el que trajo del Punto de Venta, o ninguno."""
        self.ensure_one()
        return self._tint_recipe().get('pos_discount', 0)

    def _promotion_fallback_values(self):
        # La base entintada vuelve al acuerdo de su base y su color o, sin él, a su descuento propio.
        if not self._tint_recipe():
            return super()._promotion_fallback_values()
        rule = self._get_agreement_rule()
        if rule.get('type') in ('fixed_price', 'base_fixed_price', 'discount'):
            # El precio fijo ya está en el precio del entintado: aquí solo va su badge.
            discount, (rule_type, origin, rule_id) = self._agreement_discount_badge(rule)
            return {
                'promo_reward_id': False,
                'discount': discount,
                'technical_discount': discount,
                'pricing_rule_type': rule_type,
                'pricing_rule_origin': origin,
                'pricing_rule_id': rule_id,
            }
        discount = self._tint_own_discount()
        return {
            'promo_reward_id': False,
            'discount': discount,
            'technical_discount': discount,
            'pricing_rule_type': 'none',
            'pricing_rule_origin': False,
            'pricing_rule_id': False,
        }

    def _promotion_fallback_hint(self, price_lines, difference):
        if not self._tint_recipe():
            return super()._promotion_fallback_hint(price_lines, difference)
        rule = self._get_agreement_rule()
        if rule.get('type') in ('fixed_price', 'base_fixed_price', 'discount'):
            return {'label': rule['origin_label'], 'difference': difference(rule['discount'])}
        discount = self._tint_own_discount()
        return {
            'label': _('Desc. Punto de Venta (%.1f%%)') % discount if discount else _('sin descuento'),
            'difference': difference(discount),
        }

    def _tint_lines(self):
        return self.filtered(lambda line: line.product_id and line.tint_snapshot)

    @api.depends('tint_snapshot')
    def _compute_price_unit(self):
        tinted = self._tint_lines()
        super(SaleOrderLine, self - tinted)._compute_price_unit()
        for line in tinted.with_context(_tint_operation=_TINT_OPERATION):
            recipe = line._tint_recipe()
            line.price_unit = recipe['unit_price']
            line.technical_price_unit = line.price_unit
            line.price_origin = recipe.get('price_origin') or 'tint'
            line.price_origin_label = (recipe.get('price_origin_label') or recipe.get('pricelist_label')
                                       or _('Precio del entintado: base más colorantes'))
            line.combo_price_snapshot = False
            line.combo_package_price = 0

    @api.depends('tint_snapshot')
    def _compute_original_price_unit(self):
        return super()._compute_original_price_unit()

    def _keeps_original_price(self):
        recipe = self._tint_recipe()
        if not recipe:
            return super()._keeps_original_price()
        # Una receta creada desde el Punto de Venta no trae precios de lista: el original llega
        # con la línea.
        return 'base_list_price' not in recipe

    def _get_original_price(self):
        """Entintado: precio de lista de la base más el de sus colorantes, por envase. Salen de la
        receta, así que no cambian con el catálogo; un precio fijo de la base no los sustituye."""
        recipe = self._tint_recipe()
        if not recipe:
            return super()._get_original_price()
        if not self.product_id or not self.currency_id:
            return 0.0
        list_price = (recipe.get('base_list_price') or 0.0) + (recipe.get('colorants_list_price') or 0.0)
        return self.order_id._tint_sale_price(
            self.product_id.with_company(self.company_id), list_price)

    @api.depends('tint_snapshot')
    def _compute_discount(self):
        tinted = self._tint_lines()
        super(SaleOrderLine, self - tinted)._compute_discount()
        for line in tinted.with_context(_tint_operation=_TINT_OPERATION):
            # La promoción elegida se conserva; la reevaluación la quita si deja de proceder.
            line.update(line._line_promotion_values(line.promo_reward_id) if line.promo_reward_id
                        else line._promotion_fallback_values())

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('_tint_operation') is not _TINT_OPERATION and any(
                v.get('tint_snapshot') or v.get('tint_container_qty') for v in vals_list):
            raise ValidationError(_('Agrega los entintados desde el selector de fórmulas.'))
        return super().create(vals_list)

    def write(self, vals):
        if self.env.context.get('_tint_operation') is not _TINT_OPERATION:
            tinted = self.filtered('tint_snapshot')
            if {'tint_snapshot', 'tint_container_qty'} & vals.keys() or (
                    (_TINT_CONTROLLED_FIELDS - {'product_uom_qty'}) & vals.keys() and tinted):
                raise ValidationError(_('No se pueden modificar los envases ni los componentes de un entintado agregado.'))
            if 'product_uom_qty' in vals and tinted:
                return self._write_tint_containers(vals, tinted)
        return super().write(vals)

    def _is_editable_tint(self):
        """Entintado de una cotización sin bloquear que aún no se entrega, factura ni cobra en
        el PDV: el único que se recalcula."""
        self.ensure_one()
        order = self.order_id
        return bool(
            self.tint_snapshot and order.state in ('draft', 'sent') and not order.locked
            and not self.qty_invoiced and not self.qty_delivered
            and not self.sudo().invoice_lines.filtered(lambda invoice_line: invoice_line.parent_state != 'cancel')
            and not self.sudo().pos_order_line_ids.order_id.filtered(lambda pos_order: pos_order.state in ('paid', 'done', 'invoiced'))
        )

    def _reprice_tint(self):
        """Recalcula el entintado con la tarifa, el cliente, la posición fiscal y los envases
        del pedido, a partir de los precios de lista guardados al agregarlo. Una receta sin esos
        precios (creada en el PDV) conserva el suyo."""
        self.ensure_one()
        snapshot = self.tint_snapshot
        if 'base_list_price' not in snapshot:
            return
        order = self.order_id
        details = order._tint_price_from_list(
            self.product_id, self.tint_container_qty or self.product_uom_qty,
            snapshot['base_list_price'], snapshot['colorants_list_price'],
            self.env['tint.color'].browse(snapshot.get('color_id') or []))
        origin, origin_label, chain = order._tint_price_origin(details)
        values = {
            'tint_snapshot': dict(
                snapshot, unit_price=details['price'], pricelist_id=order.pricelist_id.id,
                pricelist_rule_id=details['pricelist_rule_id'], pricelist_label=details['pricelist_label'],
                pricelist_fixed=details['status'] == 'pricelist_fixed',
                base_fixed_price=details['base_fixed_price'],
                price_origin=origin, price_origin_label=origin_label, price_origin_chain=chain),
            'price_unit': details['price'],
            'technical_price_unit': details['price'],
            'price_origin': origin,
            'price_origin_label': origin_label,
        }
        # El acuerdo del cliente vigente: una promoción se conserva salvo ante un precio fijo
        # (del entintado o de su base), que no admite promociones.
        if not self.promo_reward_id or self._tint_agreement_blocks_promotion():
            values.update(self._promotion_fallback_values())
        if self.id != self._origin.id:
            # Formulario: la línea es un registro nuevo del onchange.
            self.update(values)
        else:
            self.with_context(_tint_operation=_TINT_OPERATION, skip_manual_discount_breakdown=True).write(values)

    @api.onchange('product_uom_qty')
    def _onchange_product_uom_qty_reprice_tint(self):
        # Solo muestra el recálculo: al guardar, el pedido descarta estos valores y la escritura
        # de la cantidad los vuelve a calcular.
        for line in self:
            if (line.tint_snapshot and _is_tint_containers(line.product_uom_qty)
                    and line._is_editable_tint()):
                line.tint_container_qty = line.product_uom_qty
                line._reprice_tint()

    def _write_tint_containers(self, vals, tinted):
        """Cambia los envases de los entintados y los recalcula como si se agregaran de nuevo
        con esa cantidad. Reescribir la cantidad que ya tienen no cuenta como cambio."""
        quantity = vals['product_uom_qty']
        _check_tint_containers(quantity)
        changed = tinted.filtered(lambda line: line.product_uom_id.compare(line.product_uom_qty, quantity))
        if any(not line._is_editable_tint() for line in changed):
            raise ValidationError(_('Solo se pueden cambiar los envases de un entintado en una cotización sin bloquear.'))
        # La misma cantidad no se escribe: aun sin cambiar, recalcularía el descuento de un
        # entintado que ya no se puede recalcular, como el de un pedido confirmado.
        unchanged = tinted - changed
        result = super(SaleOrderLine, self - unchanged).write(vals)
        other_vals = {key: value for key, value in vals.items() if key != 'product_uom_qty'}
        if unchanged and other_vals:
            super(SaleOrderLine, unchanged).write(other_vals)
        if changed:
            changed.with_context(_tint_operation=_TINT_OPERATION).write({'tint_container_qty': quantity})
            changed.order_id._reprice_tints(changed)
            # Con otra cantidad, la promoción elegida puede dejar de alcanzar su mínimo.
            if not self.env.context.get('in_loyalty_update'):
                changed.order_id._reevaluate_line_promotions()
        return result

    def unlink(self):
        if self._tint_lines().filtered(lambda line: line.state not in ('draft', 'sent', 'cancel') or line.qty_invoiced or line.qty_delivered):
            raise ValidationError(_('No se puede eliminar una base entintada confirmada o con movimientos.'))
        return super().unlink()

    def copy_data(self, default=None):
        if self.filtered('tint_snapshot'):
            raise ValidationError(_('Agrega el entintado desde sus fórmulas en la nueva cotización para actualizar su precio.'))
        return super().copy_data(default)
