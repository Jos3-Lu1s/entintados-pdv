# -*- coding: utf-8 -*-

import re

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_compare

from ..utils.origin_badge import BASE_FIXED_PRICE_LABEL, FIXED_PRICE_LABEL, format_origin_badge

PHONE_REGEX = re.compile(r'^\d{10}$')

# Marca de contexto con la que los canales de captura del usuario piden
# exigir el teléfono. create/write la retiran antes de llamar a super() para
# que los contactos que el core crea por dentro no la hereden.
REQUIRE_PARTNER_PHONE = 'entintados_require_partner_phone'

MX_COUNTRY_CODE = '52'
MX_ISO_CODE = 'MX'

# RFC: 3-4 letras + fecha (AAMMDD) + 3 caracteres de homoclave.
# La fecha se valida con mes y día en rangos válidos.
RFC_REGEX = re.compile(
    r'^[A-ZÑ&]{3,4}'
    r'\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])'
    r'[A-Z0-9]{3}$'
)

GENERIC_RFCS = {
    'XAXX010101000',  # Público en general
    'XEXX010101000',  # Extranjeros
}


def _normalize_vat(vat):
    return (vat or '').strip().upper()


def _phone_digits(phone):
    # Deja solo dígitos y, si el widget nativo antepuso el código de
    # país (+52), lo quita para comparar contra el número real de 10.
    digits = re.sub(r'\D', '', phone or '')
    if len(digits) == 12 and digits.startswith(MX_COUNTRY_CODE):
        digits = digits[len(MX_COUNTRY_CODE):]
    return digits


def _is_mexican_partner(partner):
    # Sin país registrado se considera un contacto de México.
    return not partner.country_id or partner.country_id.code == MX_ISO_CODE


def _has_phone(partner):
    # Un teléfono con solo espacios cuenta como vacío.
    return bool((partner.phone or '').strip())


def _pricing_result(rule_type, origin_type, origin_label='', price=False, discount=0.0, rule=False):
    return {
        'type': rule_type,
        'origin_type': origin_type,
        'origin_label': origin_label,
        'price': price,
        'discount': discount,
        'rule': rule,
    }


def _discount_result(origin_type, name, rule):
    return _pricing_result(
        'discount', origin_type, format_origin_badge(name, rule.discount), discount=rule.discount, rule=rule,
    )


class ResPartner(models.Model):
    _inherit = 'res.partner'

    source_id = fields.Many2one('utm.source', string='Origen', ondelete='set null', index=True)

    age = fields.Selection(
        [(str(years), str(years)) for years in range(18, 81)],
        string='Edad',
    )

    phone = fields.Char()

    is_customer = fields.Boolean(
        string="Cliente",
        help="Marca este contacto como cliente de la empresa.",
    )
    is_creditor = fields.Boolean(
        string="Acreedor",
        help="Marca este contacto como acreedor.",
    )
    is_supplier = fields.Boolean(
        string="Proveedor",
        help="Marca este contacto como proveedor de bienes o servicios.",
    )
    is_distributor = fields.Boolean(
        string="Distribuidor",
        help="Marca este contacto como distribuidor autorizado.",
    )

    # Centralizan la lógica para identificar contactos de ventas y compras,
    # evitando repetir la misma condición en dominios y filtros.
    is_sales_contact = fields.Boolean(
        string="Contacto de ventas",
        compute='_compute_is_sales_contact',
        store=True,
        help="Cliente o distribuidor. Se usa para restringir el selector de "
             "contactos en el POS y en el campo Cliente de Ventas.",
    )
    is_purchase_contact = fields.Boolean(
        string="Contacto de compras",
        compute='_compute_is_purchase_contact',
        store=True,
        help="Proveedor o acreedor. Se usa para restringir el campo "
             "Proveedor en Compras.",
    )
    
    is_told=fields.Boolean(
        string="Contado",
        default=True,
    )
    is_credit=fields.Boolean(
        string="Crédito",
        help="Marca este contacto como cliente de crédito.",
    )

    discount = fields.Float(
        string="Descuento",
        digits=(16, 2),
        help="El porcentaje colocado se aplicara sobre la lista de precios correspondiente",
    )
    discount_rule_ids = fields.One2many(
        comodel_name='res.partner.discount.rule',
        inverse_name='partner_id',
        string="Acuerdos comerciales",
        help="Reglas específicas de precios fijos y descuentos por producto, línea o esquema.",
    )
    commercial_agreements_editable = fields.Boolean(compute='_compute_commercial_agreements_editable')
    
    distributed_notes = fields.Boolean(
        string="Notas de credito distribuidas",
    )
    
    percentage_patyc = fields.Integer(
        string="Porcentaje de pago",
    )

    def _get_partner_pricing_rule(self, product):
        """
        Resuelve la regla de precio fijo o descuento aplicable para un producto
        específico conforme a la jerarquía estricta acordada:
          1. Precio fijo por producto (inviolable frente a descuentos y promociones)
          2. Descuento por producto
          3. Descuento por línea de producto
          4. Descuento por esquema de producto
          5. Descuento global del cliente (fallback res.partner.discount)
          Fallback: sin descuento (0.0).

        :param product: recordset de product.product
        :return: dict con
            - ``type``: 'fixed_price' | 'discount' | 'none'
            - ``origin_type``: 'fixed_price' | 'product' | 'line' | 'scheme' | 'global' | 'none'
            - ``origin_label``: texto del badge de origen ('' sin acuerdo)
            - ``price``: precio fijo o False
            - ``discount``: porcentaje (0.0 sin descuento)
            - ``rule``: regla aplicada o False (también False en el descuento global)
        """
        self.ensure_one()
        if not product:
            return _pricing_result('none', 'none')

        # Un acuerdo de producto con color es el del entintado: no aplica al producto vendido solo.
        def first_rule(rule_type, applied_on, field, target):
            return self.discount_rule_ids.filtered(
                lambda r: r.rule_type == rule_type and r.applied_on == applied_on and r[field] == target
                and not r.tint_color_id
            )[:1]

        fixed_rule = first_rule('fixed_price', '0_product', 'product_id', product)
        if fixed_rule:
            return _pricing_result(
                'fixed_price', 'fixed_price', FIXED_PRICE_LABEL, price=fixed_rule.fixed_price, rule=fixed_rule,
            )

        product_rule = first_rule('discount', '0_product', 'product_id', product)
        if product_rule:
            return _discount_result('product', 'Producto', product_rule)

        template = product.product_tmpl_id
        for applied_on, field, target, origin_type, prefix in (
            ('1_line', 'line_id', template.lines_product_id, 'line', 'Línea'),
            ('2_scheme', 'scheme_id', template.scheme_id, 'scheme', 'Esquema'),
        ):
            rule = target and first_rule('discount', applied_on, field, target)
            if rule:
                return _discount_result(origin_type, f"{prefix} {target.name or ''}", rule)

        if self.discount:
            discount = self.discount * 100.0
            return _pricing_result(
                'discount', 'global', format_origin_badge('Cliente', discount), discount=discount,
            )

        return _pricing_result('none', 'none')

    def _get_partner_tint_rule(self, base, color):
        """Acuerdo del cliente para el entintado de `base` con `color`.

        El acuerdo de producto de la base con ese color es el del entintado y excluye a los
        demás. Sin él, el entintado toma los acuerdos de su base con la jerarquía de
        ``_get_partner_pricing_rule``: el precio fijo de la base llega como 'base_fixed_price'
        (entra a la lista del entintado, que sigue con tarifa y rango) y el descuento de
        producto, línea o esquema llega sin ajustar: la línea lo reduce a la parte de la base.

        :param base: recordset de product.product (la base del entintado)
        :param color: recordset de tint.color; vacío si no se conoce
        :return: el mismo dict que ``_get_partner_pricing_rule`` más ``scope``:
            'tint' (acuerdo con color), 'base' (acuerdo de la base), 'order' (descuento
            global del cliente) o False sin acuerdo
        """
        self.ensure_one()
        if not base:
            return dict(_pricing_result('none', 'none'), scope=False)
        rule = color and self.discount_rule_ids.filtered(
            lambda r: r.applied_on == '0_product' and r.product_id == base and r.tint_color_id == color
        )[:1]
        if rule:
            if rule.rule_type == 'fixed_price':
                result = _pricing_result(
                    'fixed_price', 'fixed_price', FIXED_PRICE_LABEL, price=rule.fixed_price, rule=rule,
                )
            else:
                result = _discount_result('tint', 'Entintado', rule)
            return dict(result, scope='tint')
        result = self._get_partner_pricing_rule(base)
        if result['type'] == 'fixed_price':
            return dict(result, type='base_fixed_price', origin_type='base_fixed_price',
                        origin_label=BASE_FIXED_PRICE_LABEL, scope='base')
        if result['type'] == 'none':
            return dict(result, scope=False)
        return dict(result, scope='order' if result['origin_type'] == 'global' else 'base')

    @api.depends('is_customer', 'is_distributor')
    def _compute_is_sales_contact(self):
        for partner in self:
            partner.is_sales_contact = partner.is_customer or partner.is_distributor

    @api.depends('is_supplier', 'is_creditor')
    def _compute_is_purchase_contact(self):
        for partner in self:
            partner.is_purchase_contact = partner.is_supplier or partner.is_creditor

    def _raise_vat_duplicate_error(self, vat, duplicate):
        raise ValidationError(_(
            'Ya existe un contacto con el mismo RFC/VAT (%(vat)s): '
            '"%(name)s" (ID %(id)s).\n'
            'Verifica si es el mismo cliente o proveedor antes de crear uno '
            'nuevo. Si de verdad son duplicados, usa la herramienta de '
            'fusión de contactos (Contactos > seleccionar los registros > '
            'Acción > Fusionar) en lugar de conservar los dos.',
            vat=vat, name=duplicate.display_name, id=duplicate.id,
        ))

    @api.depends_context('uid')
    def _compute_commercial_agreements_editable(self):
        self.commercial_agreements_editable = self._can_edit_commercial_agreements()

    def _can_edit_commercial_agreements(self):
        return self.env.su or self.env.user.has_group('entintados_pdv.group_sale_commercial_agreements')

    def _raise_commercial_discount_access(self):
        raise AccessError(_(
            'Solo los usuarios del grupo «Gestionar acuerdos comerciales» '
            'pueden cambiar el descuento del cliente.'
        ))

    @api.model_create_multi
    def create(self, vals_list):
        payment_term = self.env.ref(
            'account.account_payment_term_immediate',
            raise_if_not_found=False,
        )

        if not self._can_edit_commercial_agreements() and any(
            float_compare(vals.get('discount') or 0.0, 0.0, precision_digits=2)
            for vals in vals_list
        ):
            self._raise_commercial_discount_access()

        seen_vats = set()
        for vals in vals_list:
            # Normalizar y validar RFC/VAT duplicado
            if isinstance(vals.get('vat'), str):
                vat = vals['vat'] = _normalize_vat(vals['vat'])

                if vat:
                    if vat not in GENERIC_RFCS and vat in seen_vats:
                        raise ValidationError(_('No puedes crear varios contactos con el mismo RFC (%s).') % vat)
                    seen_vats.add(vat)
                    duplicate = self._find_duplicate_by_vat(vat)

                    if duplicate:
                        self._raise_vat_duplicate_error(vat, duplicate)
                        
            if not vals.get('user_id'):
                vals['user_id'] = self.env.user.id

            if not vals.get('property_payment_term_id') and payment_term:
                vals['property_payment_term_id'] = payment_term.id

        if not self.env.context.get(REQUIRE_PARTNER_PHONE):
            return super().create(vals_list)
        partners = super(
            ResPartner, self.with_context(**{REQUIRE_PARTNER_PHONE: False})
        ).create(vals_list).with_env(self.env)
        # Los hijos de un contacto nuevo también se capturaron en el formulario.
        (partners | partners.child_ids)._check_phone_required()
        return partners

    def write(self, vals):
        # Reenviar el mismo descuento no es un cambio: el editor de clientes del PDV y otros
        # flujos reenvían campos que no tocaron.
        if 'discount' in vals and not self._can_edit_commercial_agreements() and any(
            float_compare(vals['discount'] or 0.0, partner.discount, precision_digits=2)
            for partner in self
        ):
            self._raise_commercial_discount_access()
        if isinstance(vals.get('vat'), str):
            vat = vals['vat'] = _normalize_vat(vals['vat'])
            if vat and vat not in GENERIC_RFCS and len(self) > 1:
                raise ValidationError(_('No puedes asignar el mismo RFC (%s) a varios contactos.') % vat)
            for partner in self:
                duplicate = self._find_duplicate_by_vat(vat, exclude_ids=partner.ids)
                if duplicate:
                    self._raise_vat_duplicate_error(vat, duplicate)
        if vals.get('active'):
            for partner in self:
                vat = vals.get('vat', partner.vat)
                duplicate = self._find_duplicate_by_vat(vat, exclude_ids=partner.ids)
                if duplicate:
                    self._raise_vat_duplicate_error(vat, duplicate)
        if not self.env.context.get(REQUIRE_PARTNER_PHONE):
            return super().write(vals)
        previous_children = self.child_ids
        updated_child_ids = [
            command[1] for command in vals.get('child_ids') or []
            if command[0] == Command.UPDATE
        ]
        result = super(
            ResPartner, self.with_context(**{REQUIRE_PARTNER_PHONE: False})
        ).write(vals)
        # Un hijo antiguo que no se tocó en este guardado no debe bloquear
        # la edición del padre.
        new_children = self.child_ids - previous_children
        updated_children = self.browse(updated_child_ids)
        (self | new_children | updated_children)._check_phone_required()
        return result

    def copy_data(self, default=None):
        vals_list = super().copy_data(default=default)
        if not self._can_edit_commercial_agreements():
            for vals in vals_list:
                vals['discount'] = 0.0
        return vals_list

    def web_save(self, vals, specification, next_id=None):
        return super(
            ResPartner, self.with_context(**{REQUIRE_PARTNER_PHONE: True})
        ).web_save(vals, specification, next_id=next_id)

    def web_save_multi(self, vals_list, specification):
        return super(
            ResPartner, self.with_context(**{REQUIRE_PARTNER_PHONE: True})
        ).web_save_multi(vals_list, specification)

    def load(self, fields, data):
        # El ORM convierte la ValidationError de cada fila en un mensaje de
        # error y revierte el lote completo si hubo alguno.
        return super(
            ResPartner, self.with_context(**{REQUIRE_PARTNER_PHONE: True})
        ).load(fields, data)

    def _check_phone_required(self):
        missing = self.filtered(lambda partner: not _has_phone(partner))
        if missing:
            raise ValidationError(_(
                'El teléfono es obligatorio. Falta en: %(names)s.',
                names=', '.join(missing.mapped('display_name')),
            ))

    @api.onchange('vat')
    def _onchange_vat_uppercase(self):
        if self.vat:
            self.vat = _normalize_vat(self.vat)

    _vat_uniq_active_idx = models.UniqueIndex(
        "(upper(trim(vat))) WHERE vat IS NOT NULL AND trim(vat) != '' AND active = true "
        "AND upper(trim(vat)) NOT IN (%s)" % ', '.join(f"'{rfc}'" for rfc in sorted(GENERIC_RFCS)),
        'Ya existe un contacto activo con este RFC.',
    )

    def _find_duplicate_by_vat(self, vat, exclude_ids=None):
        vat = _normalize_vat(vat)
        if not vat or vat in GENERIC_RFCS:
            return self.browse()
        domain = [('vat', '=ilike', vat)]
        if exclude_ids:
            domain.append(('id', 'not in', exclude_ids))
        return self.sudo().with_context(active_test=False).search(domain, limit=1)

    @api.constrains('discount')
    def _check_discount_range(self):
        # El widget de porcentaje guarda la fracción: 1.0 equivale al 100 %.
        for partner in self:
            if partner.discount < 0.0 or partner.discount > 1.0:
                raise ValidationError(_(
                    'El descuento de "%(name)s" debe encontrarse entre 0%% y 100%%.',
                    name=partner.display_name,
                ))

    @api.constrains('vat')
    def _check_vat_duplicate(self):
        for partner in self:
            duplicate = self._find_duplicate_by_vat(partner.vat, exclude_ids=partner.ids)
            if duplicate:
                self._raise_vat_duplicate_error(partner.vat, duplicate)

    @api.constrains('vat')
    def _check_vat_format(self):
        for partner in self:
            vat = _normalize_vat(partner.vat)
            if not vat or vat in GENERIC_RFCS:
                continue
            if not RFC_REGEX.match(vat):
                raise ValidationError(_(
                    'El RFC "%(vat)s" de "%(name)s" no tiene una estructura '
                    'válida. Debe ser persona física (4 letras + fecha AAMMDD '
                    '+ 3 caracteres de homoclave, 13 en total, ej. '
                    'XEXX010101000) o persona moral (3 letras + fecha AAMMDD '
                    '+ homoclave, 12 en total). Para público en general o '
                    'extranjeros sin RFC usa los genéricos: %(generic)s.',
                    vat=partner.vat, name=partner.display_name,
                    generic=' / '.join(sorted(GENERIC_RFCS)),
                ))

    @api.constrains('phone', 'country_id')
    def _check_phone_format(self):
        for partner in self:
            # La obligatoriedad se revisa solo en los canales del usuario;
            # aquí únicamente se valida el formato de lo que se capturó.
            if not _has_phone(partner):
                continue
            if _is_mexican_partner(partner):
                if not PHONE_REGEX.match(_phone_digits(partner.phone)):
                    raise ValidationError(_(
                        'El teléfono de "%(name)s" debe tener 10 dígitos '
                        '(puede incluir el +52 y espacios que agrega el '
                        'campo, pero al quitarlos deben quedar exactamente '
                        '10). Valor actual: %(phone)s.',
                        name=partner.display_name, phone=partner.phone,
                    ))
            else:
                # Para contactos extranjeros se reutiliza la validación estándar
                # de Odoo, que verifica el formato según el país (country_id).
                try:
                    partner._phone_format(
                        fname='phone',
                        country=partner.country_id,
                        raise_exception=True,
                    )
                except UserError as error:
                    raise ValidationError(_(
                        'El teléfono de "%(name)s" no es válido para '
                        '%(country)s: %(error)s',
                        name=partner.display_name,
                        country=partner.country_id.name,
                        error=str(error),
                    )) from error

    @api.model
    def _load_pos_data_fields(self, config):
        fields = super()._load_pos_data_fields(config)
        return list(dict.fromkeys(fields + [
            'discount',
            'discount_rule_ids',
            'is_credit',
            'is_customer',
            'is_distributor',
            'is_supplier',
            'is_creditor',
            'property_payment_term_id',
            'company_registry',
            'ref',
        ]))

    @api.model
    def _load_pos_data_read(self, records, config):
        return super()._load_pos_data_read(records.with_company(config.company_id) if config else records, config)

    @api.model
    def _load_pos_data_domain(self, data, config):
        domain = super()._load_pos_data_domain(data, config)
        return domain + [('is_sales_contact', '=', True)]

    @api.model
    def get_new_partner(self, config_id, domain, offset):
        config = self.env['pos.config'].browse(config_id)
        sales_domain = [('is_sales_contact', '=', True)]
        if len(domain) == 0:
            limited_partner_ids = [partner[0] for partner in config.get_limited_partners_loading(offset)]
            new_partners = self.search([('id', 'in', limited_partner_ids)] + sales_domain)
        else:
            # If search domain is not empty, we need to search inside all partners
            new_partners = self.search(domain + sales_domain, offset=offset, limit=100)
        fiscal_positions = new_partners.fiscal_position_id
        discount_rules = new_partners.discount_rule_ids
        return {
            'res.partner': self._load_pos_data_read(new_partners, config),
            'account.fiscal.position': self.env['account.fiscal.position']._load_pos_data_read(fiscal_positions, config),
            'res.partner.discount.rule': self.env['res.partner.discount.rule']._load_pos_data_read(discount_rules, config),
        }
