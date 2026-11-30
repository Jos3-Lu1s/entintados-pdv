# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..utils.default_code import REQUIRE_DEFAULT_CODE, clean_default_code
from ..utils.points import format_points

# El colorante es materia prima: solo sale vendido dentro de una base entintada.
COLORANT_FORCED_VALUES = {'sale_ok': False, 'available_in_pos': False}
MAX_ORDERS_IN_MESSAGE = 5


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    def action_view_recent_purchases(self):
        self.ensure_one()
        return self.with_context(active_test=False).product_variant_ids._action_view_recent_purchases()

    tint_role = fields.Selection(
        selection=[
            ('base', "Base"),
            ('colorant', "Colorante"),
        ],
        string="Rol en entintado",
        help="Base: envase de pintura que recibe colorante. "
             "Colorante: tinte que se dispensa por puntos.")

    # --- Solo para bases ------------------------------------------------
    tint_base_type_id = fields.Many2one(
        comodel_name='tint.base.type', string="Tipo de base",
        help="Determina cuánto colorante admite el envase.")
    tint_size_id = fields.Many2one(
        comodel_name='tint.size', string="Presentación")
    tint_capacity_points = fields.Integer(
        string="Colorante máximo (Pts.)", compute='_compute_tint_capacity',
        help="Se resuelve automáticamente desde la matriz de capacidad a "
             "partir del tipo de base y la presentación. No se captura.")
    tint_capacity_display = fields.Char(
        string="Colorante máximo", compute='_compute_tint_capacity',
        help="La misma capacidad en la notación de la operación, p. ej. 9Y 24.")

    tint_requires_extraction = fields.Boolean(
        string="Requiere extracción previa",
        related='tint_base_type_id.requires_extraction', readonly=True)
    tint_extraction_liters = fields.Float(
        string="Extraer antes de entintar (L)", digits=(12, 3),
        compute='_compute_tint_extraction_liters',
        help="Volumen que debe extraerse del envase antes de dispensar "
             "colorante. Se calcula sobre el volumen nominal de la presentación.")
    tint_operator_note = fields.Text(
        string="Instrucción al operador",
        related='tint_base_type_id.operator_note', readonly=True)

    # --- Esquemas y lineas de producto ----------------------------------
    lines_product_id = fields.Many2one(
        comodel_name='lines.product',
        string='Línea de producto',
    )
    
    scheme_id = fields.Many2one(
        related='lines_product_id.scheme',
        string='Esquema',
        store=True,
        readonly=True,
    )
    # Solo filtra las líneas en el formulario; el esquema guardado es el de la línea.
    scheme_filter_id = fields.Many2one(
        comodel_name='tint.schema',
        string='Esquema',
        compute='_compute_scheme_filter_id',
        readonly=False,
    )

    # Sin dependencias: si dependiera de la línea, borrarla vaciaría el esquema elegido.
    @api.depends()
    def _compute_scheme_filter_id(self):
        for product in self:
            product.scheme_filter_id = product.lines_product_id.scheme

    @api.onchange('lines_product_id')
    def _onchange_lines_product_id(self):
        for product in self.filtered('lines_product_id'):
            product.scheme_filter_id = product.lines_product_id.scheme

    @api.onchange('scheme_filter_id')
    def _onchange_scheme_filter_id(self):
        for product in self:
            if product.lines_product_id and product.lines_product_id.scheme != product.scheme_filter_id:
                product.lines_product_id = False

    # --- Referencia interna ---------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            clean_default_code(vals)
            if vals.get('tint_role') == 'colorant':
                vals.update(COLORANT_FORCED_VALUES)
        if not self.env.context.get(REQUIRE_DEFAULT_CODE):
            return super().create(vals_list)
        templates = super(
            ProductTemplate, self.with_context(**{REQUIRE_DEFAULT_CODE: False})
        ).create(vals_list).with_env(self.env)
        templates._check_default_code_required()
        return templates

    def write(self, vals):
        clean_default_code(vals)
        if vals.get('tint_role') == 'colorant':
            self.filtered(
                lambda p: p.tint_role != 'colorant')._check_no_open_sales_for_colorant()
        if not self.env.context.get(REQUIRE_DEFAULT_CODE):
            result = super().write(vals)
        else:
            result = super(
                ProductTemplate, self.with_context(**{REQUIRE_DEFAULT_CODE: False})
            ).write(vals)
            self._check_default_code_required()
        self._force_colorant_not_saleable()
        return result

    def web_save(self, vals, specification, next_id=None):
        return super(
            ProductTemplate, self.with_context(**{REQUIRE_DEFAULT_CODE: True})
        ).web_save(vals, specification, next_id=next_id)

    def web_save_multi(self, vals_list, specification):
        return super(
            ProductTemplate, self.with_context(**{REQUIRE_DEFAULT_CODE: True})
        ).web_save_multi(vals_list, specification)

    def load(self, fields, data):
        # El ORM convierte la ValidationError de cada fila en un mensaje de
        # error y revierte el lote completo si hubo alguno.
        return super(
            ProductTemplate, self.with_context(**{REQUIRE_DEFAULT_CODE: True})
        ).load(fields, data)

    @api.model
    def name_create(self, name):
        raise UserError(_(
            "Para crear un producto debe capturar su referencia interna. "
            "Use «Crear y editar…»."
        ))

    def _force_colorant_not_saleable(self):
        colorants = self.filtered(
            lambda p: p.tint_role == 'colorant'
            and (p.sale_ok or p.available_in_pos))
        if colorants:
            super(ProductTemplate, colorants).write(COLORANT_FORCED_VALUES)

    def _check_no_open_sales_for_colorant(self):
        # sudo: quien corrige el catálogo puede no tener acceso a Ventas.
        lines_model = self.env['sale.order.line'].sudo()
        for template in self:
            variants = template.with_context(active_test=False).product_variant_ids
            lines = lines_model.search([
                ('product_id', 'in', variants.ids),
                ('state', 'in', ('draft', 'sent', 'sale')),
            ]).filtered(lambda l: l.state != 'sale' or l.product_uom_id.compare(
                l.qty_invoiced, l.product_uom_qty) < 0)
            if not lines:
                continue
            names = sorted(set(lines.order_id.mapped('name')))
            orders = ", ".join(names[:MAX_ORDERS_IN_MESSAGE])
            if len(names) > MAX_ORDERS_IN_MESSAGE:
                orders = _("%(orders)s y %(rest)s más",
                           orders=orders, rest=len(names) - MAX_ORDERS_IN_MESSAGE)
            raise ValidationError(_(
                "No se puede marcar «%(product)s» como colorante: está en pedidos "
                "de venta abiertos o por facturar (%(orders)s). Quítalo de esos "
                "pedidos o cancélalos primero.",
                product=template.display_name,
                orders=orders,
            ))

    def _check_default_code_required(self):
        # Con más de una variante la referencia vive en cada variante y el
        # formulario de la plantilla ni siquiera muestra el campo.
        missing = self.filtered(
            lambda t: t.product_variant_count <= 1 and not t.default_code)
        if missing:
            raise ValidationError(_(
                "Debe capturar la referencia interna de los siguientes "
                "productos: %s.",
                ", ".join(missing.mapped('display_name')),
            ))

    # --- Cálculos -------------------------------------------------------

    @api.depends('tint_role', 'tint_base_type_id', 'tint_size_id')
    def _compute_tint_capacity(self):
        """Resuelve la capacidad desde la matriz.
        Es tolerante a propósito: devuelve cero si la combinación no existe,
        """
        for product in self:
            points = 0
            if product.tint_role == 'base' and product.tint_base_type_id and product.tint_size_id:
                points = product.tint_base_type_id.capacity_for(
                    product.tint_size_id, raise_if_missing=False)
            product.tint_capacity_points = points
            product.tint_capacity_display = format_points(points) if points else ""

    @api.depends('tint_role', 'tint_size_id', 'tint_base_type_id.requires_extraction',
                 'tint_base_type_id.extraction_percentage')
    def _compute_tint_extraction_liters(self):
        for product in self:
            liters = 0.0
            base_type = product.tint_base_type_id
            if (product.tint_role == 'base' and base_type.requires_extraction
                    and product.tint_size_id):
                liters = (
                    product.tint_size_id.volume_liters
                    * base_type.extraction_percentage / 100.0
                )
            product.tint_extraction_liters = liters

    # --- Validaciones ---------------------------------------------------

    @api.constrains('tint_role', 'type', 'is_storable')
    def _check_tint_product_type(self):
        """Garantiza que solo bienes almacenables con inventario activo
        puedan tener un rol de entintado (base o colorante)."""
        for product in self:
            if product.tint_role and (product.type != 'consu' or not product.is_storable):
                raise ValidationError(_(
                    "Solamente los productos de tipo «Bien» almacenables (con seguimiento de inventario) "
                    "pueden configurarse como bases o colorantes de entintado. "
                    "El producto «%(product)s» tiene tipo «%(type)s» y almacenable=%(storable)s.",
                    product=product.display_name,
                    type=product.type,
                    storable=product.is_storable,
                ))

    @api.constrains('tint_role', 'tint_base_type_id', 'tint_size_id')
    def _check_tint_base(self):
        ### Detecta la mala configuración al capturar el catálogo.

        for product in self.filtered(lambda p: p.tint_role == 'base'):
            if not product.tint_base_type_id or not product.tint_size_id:
                raise ValidationError(_(
                    "La base «%s» necesita tipo de base y presentación para "
                    "poder resolver cuánto colorante admite.",
                    product.display_name,
                ))
            product.tint_base_type_id.capacity_for(product.tint_size_id)

    @api.constrains('tint_role', 'uom_id')
    def _check_colorant_uom(self):
        point = self.env.ref('entintados_pdv.uom_tint_point', raise_if_not_found=False)
        if not point:
            return
        for product in self.filtered(lambda p: p.tint_role == 'colorant'):
            if not product.uom_id or not product.uom_id._has_common_reference(point):
                raise ValidationError(_(
                    "El colorante «%(product)s» debe medirse en una unidad "
                    "compatible con el punto (punto u onza de colorante). "
                    "Actualmente usa «%(uom)s».",
                    product=product.display_name,
                    uom=product.uom_id.display_name or "",
                ))

    @api.constrains('tint_role', 'lines_product_id')
    def _check_colorant_no_line(self):
        for product in self.filtered(lambda p: p.tint_role == 'colorant'):
            if product.lines_product_id:
                raise ValidationError(_(
                    "El colorante «%s» es un insumo universal y no puede estar "
                    "asignado a una línea de producto comercial específica.",
                    product.display_name,
                ))

    @api.constrains('type', 'uom_ids')
    def _check_combo_without_extra_uoms(self):
        # El núcleo no pasa la UdM del paquete a sus productos: un paquete en Docena cobraría 12 y
        # entregaría 1 de cada producto. Se cuentan también las archivadas: al reactivarlas volverían
        # a ofrecerse en la venta.
        for product in self.with_context(active_test=False).filtered(
            lambda p: p.type == 'combo' and p.uom_ids
        ):
            raise ValidationError(_(
                "El combo «%(product)s» solo se vende en su unidad de medida base: "
                "no puede tener unidades adicionales.",
                product=product.display_name,
            ))

    # --- Asistencia en el formulario ------------------------------------

    @api.onchange('type', 'is_storable')
    def _onchange_tint_product_type(self):
        """Limpia la configuración de entintado si el producto deja de ser
        un bien almacenable."""
        for product in self:
            if product.type != 'consu' or not product.is_storable:
                if product.tint_role:
                    product.tint_role = False
                    product.tint_base_type_id = False
                    product.tint_size_id = False
                    product.lines_product_id = False
                    product.scheme_filter_id = False

    @api.onchange('tint_role')
    def _onchange_tint_role(self):
        ### Asigna la unidad del colorante y limpia los campos del otro rol.

        for product in self:
            if product.tint_role == 'colorant':
                point = self.env.ref(
                    'entintados_pdv.uom_tint_point', raise_if_not_found=False)
                if point:
                    product.uom_id = point
                product.sale_ok = False
                product.available_in_pos = False
                product.tint_base_type_id = False
                product.tint_size_id = False
                product.lines_product_id = False
                product.scheme_filter_id = False
            elif product.tint_role != 'base':
                product.tint_base_type_id = False

    def _get_line_presentation_range(self):
        self.ensure_one()
        return self.lines_product_id.presentation_line_ids.filtered(
            lambda item: item.line_id.active and item.presentation_id == self.tint_size_id
        )[:1]

    @api.onchange('tint_base_type_id')
    def _onchange_tint_base_type_id(self):
        """Avisa en el formulario si la combinación no está en la matriz."""
        self.ensure_one()
        if self.tint_role != 'base' or not self.tint_base_type_id or not self.tint_size_id:
            return
        if not self.tint_base_type_id.capacity_for(self.tint_size_id, raise_if_missing=False):
            return {
                'warning': {
                    'title': _("Combinación sin capacidad definida"),
                    'message': _(
                        "No hay capacidad de colorante registrada para la base "
                        "«%(base)s» en la presentación «%(size)s». Captúrela en "
                        "la matriz de capacidad antes de guardar este producto.",
                        base=self.tint_base_type_id.display_name,
                        size=self.tint_size_id.display_name,
                    ),
                }
            }

    # --- Carga al POS ---------------------------------------------------

    @api.model
    def _load_pos_data_fields(self, config):
        # EXTENDS point_of_sale: agrega los campos de entintado que la caja
        # necesita (rol, tipo y presentación de la base, capacidad).
        field_names = super()._load_pos_data_fields(config)
        return field_names + [
            'tint_role', 'tint_base_type_id', 'tint_size_id',
            'tint_capacity_points', 'standard_price',
            'lines_product_id', 'scheme_id',
        ]

    @api.model
    def _load_pos_data_search_read(self, data, config):
        # EXTENDS point_of_sale: garantiza que los colorantes lleguen al POS.
        #
        # Los colorantes son insumo del entintado y el modelo les fuerza
        # sale_ok=False y available_in_pos=False, así que el dominio estándar
        # los excluye y el límite de productos podría dejarlos fuera. Se añaden aquí después
        # de la carga normal —igual que el core hace con el producto de
        # propina y los especiales— sin volverlos vendibles en caja. Al quedar
        # en data['product.template'], sus variantes product.product se cargan
        # solas por dependerse de esa lista.
        read = super()._load_pos_data_search_read(data, config)
        loaded_ids = {p['id'] for p in read}
        colorants = self.search([('tint_role', '=', 'colorant')])
        missing = colorants.filtered(lambda p: p.id not in loaded_ids)
        if missing:
            read += self._load_pos_data_read(missing, config)
        return read

    """ @api.constrains('standard_price', 'list_price')
    def cost_checkout(self):
        for product in self:
            if product.standard_price >= product.list_price:
                raise ValidationError(_(
                    'El costo (%(cost)s) no puede ser mayor o igual al precio '
                    'de venta (%(price)s) del producto "%(name)s".'
                ) % {
                    'cost': product.standard_price,
                    'price': product.list_price,
                    'name': product.name,
                }) """
    
