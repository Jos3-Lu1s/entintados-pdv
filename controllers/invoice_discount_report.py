import json
from io import BytesIO

import xlsxwriter
from werkzeug.exceptions import BadRequest, Forbidden

from odoo import http
from odoo.http import content_disposition, request

REPORT_GROUPS = ('sales_team.group_sale_manager', 'account.group_account_manager')

COLUMNS = [
    ('Fecha', 12), ('Factura', 20), ('Tipo', 16), ('Cliente', 38), ('Diario', 20), ('Vendedor', 24),
    ('Producto', 42), ('Entintado', 36), ('Parte', 12), ('Unidad de medida', 16), ('Cantidad', 12),
    ('Precio original', 16), ('Precio vendido', 16),
    ('Descuento (%)', 14), ('Importe del descuento', 20), ('Subtotal', 16), ('Costo', 16),
    ('Fuente del costo', 22), ('Margen', 16), ('Margen (%)', 12), ('Origen del precio', 26),
    ('Tipo de acuerdo', 24), ('Detalle', 36),
]
MONEY_COLUMNS = (11, 12, 14, 15, 16, 18)
PERCENT_COLUMN = 19
# Columnas con total al final de la hoja: importe del descuento, subtotal, costo y margen. La cantidad
# no se totaliza: mezcla unidades de medida distintas (envases, piezas, puntos de colorante).
TOTAL_COLUMNS = (14, 15, 16, 18)


class InvoiceDiscountExport(http.Controller):

    @http.route('/entintados_pdv/invoice-discounts/xlsx', type='http', auth='user', methods=['GET', 'POST'])
    def download_invoice_discounts(self, domain='[]', companies='[]'):
        env = request.env
        if not any(env.user.has_group(group) for group in REPORT_GROUPS):
            raise Forbidden()
        try:
            domain = json.loads(domain)
            companies = json.loads(companies)
            if not isinstance(domain, list) or not isinstance(companies, list):
                raise ValueError
        except ValueError:
            raise BadRequest('Filtros del reporte inválidos') from None
        report = env['invoice.discount.report']
        if companies:
            report = report.with_context(allowed_company_ids=companies)
        rows = report.search(domain)
        return request.make_response(self._workbook(rows), headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition('Reporte de descuentos.xlsx')),
            ('Cache-Control', 'no-store'),
        ])

    def _workbook(self, rows):
        output = BytesIO()
        with xlsxwriter.Workbook(output, {
            'in_memory': True, 'strings_to_formulas': False, 'strings_to_urls': False,
        }) as workbook:
            sheet = workbook.add_worksheet('Descuentos')
            formats = {
                'header': workbook.add_format({'bold': True, 'bg_color': '#DCE8F5', 'border': 1,
                                               'text_wrap': True, 'valign': 'vcenter'}),
                'date': workbook.add_format({'num_format': 'dd/mm/yyyy'}),
                'money': workbook.add_format({'num_format': '#,##0.00'}),
                'percent': workbook.add_format({'num_format': '0.00%'}),
                'total_label': workbook.add_format({'bold': True, 'top': 1}),
                'total': workbook.add_format({'bold': True, 'top': 1, 'num_format': '#,##0.00'}),
            }
            sheet.write_row(0, 0, [label for label, _width in COLUMNS], formats['header'])
            sheet.set_row(0, 30)
            sheet.freeze_panes(1, 0)
            for index, (_label, width) in enumerate(COLUMNS):
                cell_format = None
                if index == 0:
                    cell_format = formats['date']
                elif index in MONEY_COLUMNS:
                    cell_format = formats['money']
                elif index == PERCENT_COLUMN:
                    cell_format = formats['percent']
                sheet.set_column(index, index, width, cell_format)
            if rows:
                self._write_rows(sheet, rows, formats)
            else:
                sheet.write(1, 0, 'Sin facturas para los filtros seleccionados.')
        return output.getvalue()

    def _write_rows(self, sheet, rows, formats):
        labels = {
            name: dict(rows._fields[name]._description_selection(rows.env))
            for name in ('move_type', 'cost_source', 'price_origin', 'pricing_rule_type', 'tint_part')
        }
        totals = dict.fromkeys(TOTAL_COLUMNS, 0.0)
        for row_index, row in enumerate(rows, 1):
            values = [
                row.invoice_date or None,
                row.move_name or '',
                labels['move_type'].get(row.move_type, ''),
                self._partner_label(row.partner_id),
                row.journal_id.name or '',
                row.invoice_user_id.name or '',
                self._product_label(row.product_id),
                row.tint_name or '',
                labels['tint_part'].get(row.tint_part, ''),
                row.product_uom_id.name or '',
                row.quantity,
                row.price_original,
                row.price_sold,
                row.discount,
                row.discount_amount,
                row.price_subtotal,
                row.cost,
                labels['cost_source'].get(row.cost_source, ''),
                row.margin,
                row.margin_percent,
                labels['price_origin'].get(row.price_origin, 'Sin origen'),
                labels['pricing_rule_type'].get(row.pricing_rule_type, 'Sin origen'),
                row.pricing_rule_origin or row.promotion_reward_id.display_name or '',
            ]
            sheet.write_row(row_index, 0, values)
            for column in TOTAL_COLUMNS:
                totals[column] += values[column] or 0.0
        last = len(rows)
        sheet.autofilter(0, 0, last, len(COLUMNS) - 1)
        sheet.write(last + 1, 0, 'Total', formats['total_label'])
        for column, amount in totals.items():
            sheet.write_number(last + 1, column, amount, formats['total'])

    @staticmethod
    def _partner_label(partner):
        if not partner:
            return ''
        return f'[{partner.vat}] {partner.name}' if partner.vat else partner.name

    @staticmethod
    def _product_label(product):
        if not product:
            return ''
        code = product.default_code
        return f'[{code}] {product.name}' if code else product.name
