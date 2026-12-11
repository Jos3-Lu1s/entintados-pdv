# -*- coding: utf-8 -*-
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare, float_is_zero, float_round

_logger = logging.getLogger(__name__)


class PosOrder(models.Model):
    _inherit = "pos.order"

    order_promo_reward_id = fields.Many2one(
        comodel_name='loyalty.reward',
        string='Promoción de pedido',
        copy=False,
        ondelete='set null',
    )
    invoice_split_count = fields.Integer(string="Facturas a generar", default=1, copy=False)
    split_invoice_ids = fields.Many2many(
        "account.move", "pos_order_split_invoice_rel", "order_id", "move_id",
        string="Facturas divididas", copy=False,
    )
    entintados_invoice_count = fields.Integer(
        string="Facturas", compute="_compute_entintados_invoice_count")

    def _get_invoice_lines_values(self, line_values, pos_line, move_type):
        values = super()._get_invoice_lines_values(line_values, pos_line, move_type)
        description, _note = pos_line._tint_invoice_description()
        if description:
            values['name'] = description
        return values

    def _prepare_invoice_lines(self, move_type):
        commands = []
        for order in self:
            notes = {}
            for line in order.lines:
                description, note = line._tint_invoice_description()
                if description and line.customer_note:
                    notes[(line.product_id.id, description, line.customer_note)] = note
            current = (False, '')
            for command in super(PosOrder, order)._prepare_invoice_lines(move_type):
                values = command[2]
                if values.get('display_type') == 'line_note':
                    key = (*current, values.get('name'))
                    if key in notes:
                        note = notes[key]
                        current = (False, '')
                        if not note:
                            continue
                        values['name'] = note
                else:
                    current = (values.get('product_id'), values.get('name'))
                commands.append(command)
        return commands

    @api.model
    def _process_order(self, order, existing_order):
        if order.get('is_refund') or order.get('refunded_order_id') or any(
                command[2].get('refunded_orderline_id')
                for command in order.get('lines', [])
                if len(command) > 2 and isinstance(command[2], dict)):
            raise UserError(_('La opción de reembolso está bloqueada en el punto de venta.'))
        for command in order.get('lines', []):
            if len(command) < 3 or not isinstance(command[2], dict):
                continue
            values = command[2]
            if float(values.get('qty') or 0) < 0:
                product = self.env['product.product'].browse(values.get('product_id'))
                sale_line = self.env['sale.order.line'].browse(values.get('sale_order_line_id'))
                if not (product.is_accounting_advance or values.get('advance_source_ref') or sale_line.is_downpayment):
                    raise UserError(_('La opción de reembolso está bloqueada en el punto de venta.'))
        # combo_parent_id se enlaza al final del super(); antes de eso todo
        # colorante hijo parece suelto. Las devoluciones (qty <= 0) no se tocan.
        previous_lines = existing_order.lines if existing_order else self.env['pos.order.line']
        processor = self.with_context(
            previous_pos_sale_line_ids=previous_lines.sale_order_line_id.ids,
            previous_pos_sale_notes={line.sale_order_line_id.id: line.customer_note
                                     for line in previous_lines if line.sale_order_line_id},
        )
        order_id = super(PosOrder, processor)._process_order(
            order, existing_order.with_env(processor.env) if existing_order else existing_order,
        )
        self.browse(order_id)._check_pos_refunds_disabled()
        self.browse(order_id)._check_colorant_lines()
        self.browse(order_id)._check_pricing_coherence()
        return order_id

    def _check_pricing_coherence(self):
        """Rechaza líneas cuyo acuerdo, promoción o descuento no pueden darse juntos.

        Solo revisa los datos de la propia línea (y, en un producto de combo, los de su paquete): el
        pedido ya está cobrado y el acuerdo vigente pudo cambiar después de cargar la caja. El
        descuento de un colorante no se revisa: el core le copia el de su base entintada y el
        colorante vale 0. El producto de un combo lleva el descuento y el acuerdo de su paquete.
        """
        digits = self.env['decimal.precision'].precision_get('Discount')
        for order in self:
            reward = order.order_promo_reward_id
            if reward and not (reward._is_line_promotion() and reward.discount_applicability == 'order'):
                raise UserError(_(
                    "La recompensa «%(reward)s» del pedido %(order)s no es una promoción de pedido.",
                    reward=reward.display_name, order=order.name,
                ))
            for line in order.lines.filtered(lambda l: l.qty > 0):
                values = {'product': line.product_id.display_name, 'order': order.name}
                is_colorant = line.product_id.tint_role == 'colorant'
                if line.pricing_rule_type in ('fixed_price', 'base_fixed_price') and not float_is_zero(
                    line.discount, precision_digits=digits,
                ):
                    raise UserError(_(
                        "La línea «%(product)s» del pedido %(order)s tiene precio fijo de acuerdo: "
                        "no admite descuento.", **values,
                    ))
                if is_colorant and (line.promo_reward_id or line.pricing_rule_type not in (False, 'none')):
                    raise UserError(_(
                        "El colorante «%(product)s» del pedido %(order)s no lleva acuerdo ni promoción: "
                        "el entintado se cobra en su base.", **values,
                    ))
                package = line.combo_item_id and line.combo_parent_id
                if package and (
                    float_compare(line.discount, package.discount, precision_digits=digits)
                    or (line.pricing_rule_type or 'none') != (package.pricing_rule_type or 'none')
                ):
                    raise UserError(_(
                        "El producto «%(product)s» del combo «%(package)s» en el pedido %(order)s "
                        "no lleva el descuento de su paquete.",
                        package=package.product_id.display_name, **values,
                    ))
                if line.promo_reward_id and not line.promo_reward_id._is_line_promotion():
                    raise UserError(_(
                        "La recompensa «%(reward)s» de la línea «%(product)s» no es una promoción por línea.",
                        reward=line.promo_reward_id.display_name, **values,
                    ))
                if line.promo_reward_id and not line._admits_pos_line_promotion():
                    raise UserError(_(
                        "La línea «%(product)s» del pedido %(order)s no admite promociones.", **values,
                    ))
                # El producto de un combo copia la promoción que guarda su paquete.
                inherits_promotion = package and package.promo_reward_id
                if (line.pricing_rule_type == 'promo' and not line.promo_reward_id
                        and not line.reward_id and not inherits_promotion):
                    raise UserError(_(
                        "La línea «%(product)s» del pedido %(order)s indica una promoción que no trae.",
                        **values,
                    ))

    def _check_pos_refunds_disabled(self):
        for order in self:
            if order.is_refund or order.amount_total < 0 or order.lines.filtered(
                    lambda line: line.refunded_orderline_id or (line.qty < 0 and not line._is_accounting_advance_line())):
                raise UserError(_('La opción de reembolso está bloqueada en el punto de venta.'))

    def _check_colorant_lines(self):
        loose = self.lines.filtered(
            lambda l: l.product_id.tint_role == 'colorant'
            and l.qty > 0
            and not l.combo_parent_id)
        if loose:
            raise UserError(_(
                "El pedido %(order)s tiene colorantes sin su base entintada: "
                "%(products)s. Los colorantes solo se venden dentro de un "
                "producto entintado.",
                order=self.name,
                products=", ".join(loose.product_id.mapped('display_name')),
            ))

    def _entintados_split_move_vals(self, move_vals, n):
        """n copias de move_vals con cantidades repartidas; la última absorbe el residuo."""
        prec = self.env["decimal.precision"].precision_get("Product Unit of Measure")
        vals_list = []
        for i in range(n):
            vals = dict(move_vals)
            lines = []
            for cmd in move_vals.get("invoice_line_ids", []):
                if cmd[0] == 0 and isinstance(cmd[2], dict) and not cmd[2].get("display_type"):
                    line = dict(cmd[2])
                    total_qty = line.get("quantity", 0.0)
                    part = float_round(total_qty / n, precision_digits=prec)
                    line["quantity"] = part if i < n - 1 else total_qty - part * (n - 1)
                    lines.append((0, cmd[1], line))
                else:
                    lines.append(cmd)
            vals["invoice_line_ids"] = lines
            if vals.get("ref"):
                vals["ref"] = "%s (%d/%d)" % (vals["ref"], i + 1, n)
            if i > 0:
                # Solo la primera factura queda ligada a la orden (account_move)
                vals.pop("pos_order_ids", None)
                vals.pop("pos_refunded_invoice_ids", None)
            vals_list.append(vals)
        return vals_list

    def _create_invoice(self, move_vals):
        self._check_restored_order_invoicing()
        n = self.invoice_split_count if len(self) == 1 else 1
        if n <= 1 or self.is_refund:
            return super()._create_invoice(move_vals)
        if self.config_id.cash_rounding:
            raise UserError(_("No se puede dividir la factura cuando el POS usa redondeo de efectivo."))

        AccountMove = self.env["account.move"].sudo().with_company(self.company_id)
        currency = self.currency_id
        invoices = self.env["account.move"].browse()
        vals_list = self._entintados_split_move_vals(move_vals, n)

        for i, vals in enumerate(vals_list, start=1):
            ctx_move = AccountMove.with_context(
                default_move_type=vals["move_type"], linked_to_pos=True)
            if i == n:
                target = currency.round(self.amount_total - sum(invoices.mapped("amount_total")))
                invoice, note = self._entintados_create_balanced_invoice(
                    ctx_move, vals, target, 0.05 * n)
            else:
                invoice, note = ctx_move.create(vals), None
            body = _("Factura %(i)s de %(n)s creada desde el punto de venta (orden %(order)s).",
                     i=i, n=n, order=self.name)
            if note:
                body += " " + _("Redondeo: %s", note)
            invoice.message_post(body=body)
            invoices |= invoice

        self.split_invoice_ids = invoices
        return invoices[0]

    def _reconcile_invoice_payments(self, invoice, payment_moves):
        res = super()._reconcile_invoice_payments(invoice, payment_moves)
        if len(self) != 1:
            return res
        extras = self.split_invoice_ids - invoice
        if not extras:
            return res

        company = self.company_id

        extras.filtered(lambda m: m.state == "draft").sudo().with_company(company) \
            .with_context(**self._get_invoice_post_context())._post()

        receivable_account = self.env["res.partner"]._find_accounting_partner(
            invoice.partner_id).with_company(company).property_account_receivable_id
        if receivable_account.reconcile:
            payment_lines = payment_moves.pos_payment_ids \
                ._get_receivable_lines_for_invoice_reconciliation(receivable_account) \
                .filtered(lambda l: not l.reconciled)
            extra_lines = extras.line_ids.filtered(
                lambda l: l.account_id == receivable_account and not l.reconciled)
            (payment_lines | extra_lines).sudo().with_company(company).reconcile()

        if self.env.context.get("generate_pdf", True):
            for extra in extras:
                extra.with_context(skip_invoice_sync=True)._generate_and_send()
        return res

    """ def _entintados_adjust_rounding(self, invoices):

        _logger.warning("[ENTINTADOS] AJUSTE LLAMADO orden=%s facturas=%s",
                        self.name, invoices.mapped("name"))
        currency = self.currency_id
        last = invoices[-1]
        target = currency.round(self.amount_total - sum(invoices[:-1].mapped("amount_total")))
        diff = currency.round(last.amount_total - target)
        _logger.warning("[ENTINTADOS] total_orden=%s objetivo=%s ultima=%s diff=%s estado=%s",
                        self.amount_total, target, last.amount_total, diff, last.state)
        result = ""

        if currency.is_zero(diff):
            result = "sin diferencia"
        elif abs(diff) > 0.10:
            result = "diferencia demasiado grande (%s)" % diff
        else:
            lines = last.invoice_line_ids.filtered(lambda l: not l.display_type and l.quantity)
            ordered = list(lines.sorted("sequence", reverse=True))
            step = currency.rounding
            done = False
            for k in range(1, 11):
                for line in ordered:
                    original = line.price_unit
                    for sign in (-1, 1):
                        line.write({"price_unit": original + sign * step * k})
                        last.invalidate_recordset()
                        _logger.warning("[ENTINTADOS] intento k=%s sign=%s linea=%s precio=%s -> total=%s",
                                        k, sign, line.id, line.price_unit, last.amount_total)
                        if currency.is_zero(last.amount_total - target):
                            result = "ajustado: precio %s -> %s" % (original, line.price_unit)
                            done = True
                            break
                    if done:
                        break
                    line.write({"price_unit": original})
                if done:
                    break
            if not done:
                result = "no se pudo cuadrar (diferencia %s)" % diff

        last.message_post(body="Redondeo de división: objetivo %s, total de esta factura %s. Resultado: %s"
                          % (target, last.amount_total, result))
        return True """

    def _entintados_create_balanced_invoice(self, AccountMove, vals, target, max_diff):
        """Crea la última factura y, si su total no coincide con el objetivo,
        la recrea con el precio unitario de una línea ajustado en centavos."""
        currency = self.currency_id
        invoice = AccountMove.create(vals)
        diff = currency.round(invoice.amount_total - target)
        if currency.is_zero(diff):
            return invoice, _("total cuadrado sin ajuste")
        if abs(diff) > max_diff:
            return invoice, _("diferencia demasiado grande (%s), sin ajuste", diff)

        cmds = vals["invoice_line_ids"]
        candidates = [
            idx for idx, c in enumerate(cmds)
            if c[0] == 0 and isinstance(c[2], dict)
            and not c[2].get("display_type") and c[2].get("quantity")
        ]
        candidates.sort(
            key=lambda idx: cmds[idx][2].get("price_unit", 0.0) * cmds[idx][2].get("quantity", 0.0),
            reverse=True,
        )
        step = currency.rounding
        sign = -1 if diff > 0 else 1     # bajar si sobra, subir si falta

        for idx in candidates[:2]:
            line = cmds[idx][2]
            qty = line["quantity"]
            # Tasa de impuestos de la línea (si no se puede leer, se asume 16%)
            tax_ids = []
            for c in line.get("tax_ids") or []:
                if c[0] == 6:
                    tax_ids = list(c[2])
                elif c[0] == 4:
                    tax_ids.append(c[1])
            taxes = self.env["account.tax"].browse(tax_ids).filtered(
                lambda t: t.amount_type == "percent" and not t.price_include)
            rate = sum(taxes.mapped("amount")) / 100.0 if taxes else 0.16
            # Cuánto mueve el total de la factura cada centavo del precio unitario
            per_step = qty * step * (1 + rate)
            k_est = max(1, int(round(abs(diff) / per_step))) if per_step else 1

            for k in range(max(1, k_est - 2), k_est + 3):
                new_cmds = list(cmds)
                new_line = dict(line)
                old_price = line.get("price_unit", 0.0)
                new_line["price_unit"] = old_price + sign * step * k
                new_cmds[idx] = (0, cmds[idx][1], new_line)
                invoice.unlink()
                invoice = AccountMove.create(dict(vals, invoice_line_ids=new_cmds))
                if currency.is_zero(invoice.amount_total - target):
                    return invoice, _(
                        "ajustado: precio de la línea %(idx)s %(old)s -> %(new)s",
                        idx=idx + 1, old=old_price, new=new_line["price_unit"])

        # Sin éxito: se deja la factura original, sin ajustar
        invoice.unlink()
        invoice = AccountMove.create(vals)
        return invoice, _("no se pudo cuadrar (diferencia %s)", diff)

    @api.depends("account_move", "split_invoice_ids")
    def _compute_entintados_invoice_count(self):
        for order in self:
            order.entintados_invoice_count = len(order.account_move | order.split_invoice_ids)

    def action_view_invoice(self):
        # Preserve the native button name: pos_sale extends this same button.
        return self.action_view_invoice_custom()

    def action_view_invoice_custom(self):
        self.ensure_one()
        invoices = self.account_move | self.split_invoice_ids
        if len(invoices) <= 1 and (not invoices or self.account_move):
            return super().action_view_invoice()
        if len(invoices) == 1:
            return {
                "name": _("Recibo/Factura"),
                "view_mode": "form",
                "res_model": "account.move",
                "res_id": invoices.id,
                "type": "ir.actions.act_window",
            }
        return {
            "name": _("Facturas de cliente"),
            "view_mode": "list,form",
            "res_model": "account.move",
            "type": "ir.actions.act_window",
            "domain": [("id", "in", invoices.ids)],
            "context": {"default_move_type": "out_invoice"},
        }
    def action_open_split_invoice_wizard(self):
        self.ensure_one()
        return {
            "name": _("Facturar en varias facturas"),
            "type": "ir.actions.act_window",
            "res_model": "pos.order.split.invoice.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_order_id": self.id, "default_invoice_count": 2},
        }
