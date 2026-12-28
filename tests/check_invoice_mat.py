"""Render the invoice design in a rolled-back transaction."""
import os
import sys
import odoo
if not hasattr(odoo, 'Command'):
    import odoo.init
from odoo import api, Command, SUPERUSER_ID
from odoo.modules.registry import Registry
from odoo.tools import config
from odoo.tools.convert import convert_file
from odoo.tools.image import image_data_uri

from common_pdf import render_offline_pdf


def printed_amounts(table):
    rows = table.xpath('./tbody/tr[td and not(td[@colspan])]')
    return [float(''.join(char for char in row.xpath('./td')[-1].text_content() if char.isdigit() or char == '.'))
            for row in rows]


database = sys.argv[1]
config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', database, '--no-http',
    '--db_host=' + os.environ['HOST'], '--db_user=' + os.environ['USER'],
    '--db_password=' + os.environ['PASSWORD']])
previews = '/mnt/extra-addons/modules/entintados_pdv/tmp/pdfs/'
with Registry(database).cursor() as cr:
    env = api.Environment(cr, SUPERUSER_ID, {})
    try:
        convert_file(env, 'entintados_pdv', 'report/invoice_mat.xml', {}, mode='update')
        if '--install' in sys.argv:
            cr.commit()
            print('Installed invoice templates in ' + database)
            raise SystemExit(0)
        company = env['res.company'].create({'name': 'Diseño de factura QA',
            'country_id': env.ref('base.mx').id, 'currency_id': env.ref('base.MXN').id})
        env['account.chart.template'].try_loading('mx', company=company, install_demo=False)
        env = env(context=dict(env.context, allowed_company_ids=company.ids))
        partner = env['res.partner'].create({'name': 'Cliente factura QA', 'phone': '5551234567',
            'is_customer': True})
        item = env['product.product'].create({'name': 'Pintura factura QA', 'default_code': 'FACTURA-QA',
            'list_price': 100})
        invoice, vendor = env['account.move'].create([{'move_type': move_type, 'partner_id': partner.id,
            'invoice_date': '2026-01-15', 'invoice_line_ids': [Command.create({'product_id': item.id,
                'quantity': quantity, 'price_unit': 100}) for quantity in (3, 0.5)]}
            for move_type in ('out_invoice', 'in_refund')])
        assert invoice.invoice_line_ids.tax_ids, 'Default sale tax'
        from lxml import etree
        native_view = etree.parse('/usr/lib/python3/dist-packages/odoo/addons/mail/static/src/core/common/attachment_view.xml')
        assert native_view.xpath('//iframe[@t-ref="iframeViewerPdf"]')
        bundle = env['ir.qweb']._get_asset_bundle('web.assets_web', css=True, js=True)
        assert b'matPdfSource' in bundle.js().raw
        assert invoice._mat_report_header()['stage'] in ('Facturado', 'Factura en borrador', 'Cancelado')
        preview = invoice.action_get_mat_preview()
        assert '/entintados_pdv.report_invoice_live/' in preview['url']
        live, _ = env['ir.actions.report']._render_qweb_html('entintados_pdv.action_report_invoice_live', invoice.ids)
        assert b'mat_invoice_lines' in live
        html, _ = env['ir.actions.report']._render_qweb_html('account.account_invoices', invoice.ids)
        assert b'mat-invoice' in html
        from lxml import html as html_parser
        document = html_parser.fromstring(html)
        logo = invoice.company_id.logo
        assert document.xpath('//img[@alt="Logotipo de la empresa"]/@src') == (
            [image_data_uri(logo)] if logo else []
        )
        table = document.xpath('//table[@name="mat_invoice_lines"]')[0]
        count = len(table.xpath('./thead/tr/th'))
        for row in table.xpath('./tbody/tr[td and not(td[@colspan])]'):
            assert len(row.xpath('./td')) == count, 'Invoice column alignment'
        assert printed_amounts(table) == [300, 50], printed_amounts(table)
        assert 'Valor unitario' in table.text_content()
        assert 'Impuestos' not in table.xpath('./thead')[0].text_content()
        assert 'Unidades' not in table.text_content()
        product = invoice.invoice_line_ids.filtered(lambda line: line.display_type == 'product')[:1]
        original = (invoice.amount_untaxed, invoice.amount_tax, invoice.amount_total)
        values = invoice._mat_invoice_line_values(product)
        assert values['code'] == ' + '.join(filter(None, [product.product_id.default_code, product.tint_color_code]))
        # Tax-included prices must display a net value, with a separate discount.
        tax = env['account.tax'].create({'name': 'IVA incluido QA', 'amount': 16,
            'type_tax_use': 'sale', 'price_include_override': 'tax_included'})
        if product.tax_ids:
            tax.tax_group_id = product.tax_ids[:1].tax_group_id
        probe = env['account.move.line'].new({'move_id': invoice.id, 'product_id': product.product_id.id,
            'price_unit': 116, 'quantity': 2, 'discount': 10, 'tax_ids': [(6, 0, tax.ids)]})
        result = invoice._mat_invoice_line_values(probe)
        assert abs(result['unit'] - 100) < .01, result
        assert abs(result['discount'] - 20) < .01, result
        assert original == (invoice.amount_untaxed, invoice.amount_tax, invoice.amount_total)
        discounted = env['account.move'].create({'move_type': 'out_invoice',
            'partner_id': invoice.partner_id.id, 'journal_id': invoice.journal_id.id,
            'invoice_date': invoice.invoice_date,
            'invoice_line_ids': [Command.create({'product_id': product.product_id.id,
                'name': 'Pintura para fachada', 'account_id': product.account_id.id,
                'tint_part': 'base', 'tint_color_code': 'B0827',
                'quantity': 2, 'price_unit': 116, 'discount': 10,
                'tax_ids': [Command.set(tax.ids)]})]})
        summary = discounted._mat_invoice_discount_summary()
        assert abs(summary['discount'] - 20) < .01, summary
        assert abs(summary['gross'] - 200) < .01, summary
        discounted_html, _ = env['ir.actions.report']._render_qweb_html('account.account_invoices', discounted.ids)
        assert b'Descuento' in discounted_html
        printed = html_parser.fromstring(discounted_html).xpath('//table[@name="mat_invoice_lines"]')[0]
        assert printed_amounts(printed) == [200], printed_amounts(printed)
        assert 'B0827' in printed.text_content(), 'Tint color code on the printed invoice'
        os.makedirs(previews, exist_ok=True)
        with open(previews + 'invoice_mat_preview.html', 'wb') as stream:
            stream.write(html)
        pdf, _ = render_offline_pdf(env['ir.actions.report'], 'account.account_invoices', invoice.ids)
        with open(previews + 'invoice_mat_preview.pdf', 'wb') as stream:
            stream.write(pdf)
        pdf, _ = render_offline_pdf(env['ir.actions.report'], 'account.account_invoices', discounted.ids)
        with open(previews + 'invoice_mat_discount_preview.pdf', 'wb') as stream:
            stream.write(pdf)
        # Supplier credit notes continue using the original layout.
        html, _ = env['ir.actions.report']._render_qweb_html('account.account_invoices', vendor.ids)
        assert b'mat-document-header' not in html
        print('PASS: invoice HTML/PDF rendered; supplier layout preserved')
    finally:
        cr.rollback()
