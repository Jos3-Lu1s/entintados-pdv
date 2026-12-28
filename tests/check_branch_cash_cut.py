"""Validate the cash cut with real reconciliation records; rollback all fixtures."""
import sys
from unittest.mock import patch

from lxml import html as html_parser

from odoo import api, Command, fields, SUPERUSER_ID
from odoo.exceptions import UserError
from odoo.modules.registry import Registry
from odoo.tools import config
from odoo.tools.convert import convert_file

from common_pdf import render_offline_pdf


database = sys.argv[1] if len(sys.argv) > 1 else 'OSEL_UAT'
config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', database, '--no-http'])
with Registry(database).cursor() as cr:
    env = api.Environment(cr, SUPERUSER_ID, {'mail_notify_force_send': False})
    convert_file(env, 'entintados_pdv', 'report/branch_cash_cut.xml', {}, mode='update')
    company = env['res.company'].create({
        'name': 'Cash cut test company', 'country_id': env.ref('base.mx').id,
        'currency_id': env.ref('base.MXN').id,
    })
    env['account.chart.template'].try_loading('mx', company=company, install_demo=False)
    env = env(context=dict(env.context, allowed_company_ids=company.ids))
    partner = env['res.partner'].create({
        'name': 'Cash cut test customer', 'phone': '5551234567', 'is_customer': True,
        'is_credit': True, 'credit_limit': 1000,
    })
    today = fields.Date.context_today(env['branch.cash.cut'])
    sale_journal = env['account.journal'].search([('company_id', '=', company.id), ('type', '=', 'sale')], limit=1)
    bank = env['account.journal'].search([('company_id', '=', company.id), ('type', '=', 'bank')], limit=1)
    income = env['account.account'].search([('company_ids', 'in', company.ids), ('account_type', '=', 'income')], limit=1)
    assert sale_journal and bank and income
    outstanding = env['account.account'].create({
        'name': 'Cash cut test outstanding', 'code': 'CUTTEST01', 'account_type': 'asset_current',
        'reconcile': True, 'company_ids': [Command.set(company.ids)],
    })
    sale = env['sale.order'].create({'partner_id': partner.id})
    product = env['product.product'].create({
        'name': 'Cash cut test service', 'type': 'service', 'default_code': 'CASH-CUT-TEST',
    })
    sale_line = env['sale.order.line'].create({
        'order_id': sale.id, 'product_id': product.id, 'name': 'Cash cut test',
        'product_uom_qty': 1, 'price_unit': 100,
    })
    invoice = env['account.move'].create({
        'move_type': 'out_invoice', 'partner_id': partner.id, 'journal_id': sale_journal.id,
        'invoice_date': today, 'l10n_mx_edi_payment_policy': 'PPD',
        'invoice_line_ids': [Command.create({
            'name': 'Cash cut test', 'account_id': income.id, 'quantity': 1,
            'price_unit': 100, 'tax_ids': [Command.clear()], 'sale_line_ids': [Command.link(sale_line.id)],
        })],
    })
    with patch.object(type(invoice), '_l10n_mx_edi_cfdi_invoice_try_send', return_value=None):
        invoice.with_context(bypass_risk=True).action_post()
    assert invoice.state == 'posted' and invoice.l10n_mx_edi_payment_policy == 'PPD'
    receivable = invoice.line_ids.filtered(lambda line: line.account_type == 'asset_receivable')
    for amount in (20, 30):
        payment = env['account.payment'].create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': partner.id,
            'journal_id': bank.id, 'date': today, 'amount': amount,
            'force_outstanding_account_id': outstanding.id,
            'destination_account_id': receivable.account_id.id,
        })
        payment.action_post()
        (receivable | payment.move_id.line_ids.filtered(lambda line: line.account_id == receivable.account_id)).reconcile()
    cut = env['branch.cash.cut'].create({'date_from': today, 'date_to': today})
    assert cut.include_pos and cut.include_sale
    action = cut.action_open_cut()
    assert action['res_model'] == 'branch.cash.cut.line'
    header = env[action['res_model']].with_context(**action['context'])
    filters = header.action_change_filters()
    assert filters['target'] == 'new' and filters['context']['default_date_from'] == today
    assert filters['context']['default_include_pos'] and filters['context']['default_include_sale']
    assert filters['context']['default_sale_payment_type'] == 'cash'
    detail_action = header.action_print_detail()
    assert detail_action['type'] == 'ir.actions.act_url'
    assert detail_action['url'].startswith(f'/report/pdf/entintados_pdv.branch_cash_cut_detail_pdf/{cut.id}?')
    invoice_lines = [('cut_id', '=', cut.id), ('invoice_id', '=', invoice.id)]
    assert not env['branch.cash.cut.line'].search_count(invoice_lines)
    cut.sale_payment_type = 'credit'
    cut.action_open_cut()
    line = env['branch.cash.cut.line'].search(invoice_lines)
    assert len(line) == 1 and line.credit_billed == 100 and not line.net
    receipts = [row for row in cut._collect_rows() if row['invoice_id'] == invoice.id and row.get('payment_move_id')]
    assert sorted(row['credit_receipts'] for row in receipts) == [20, 30]
    assert sum(row['net'] for row in receipts) == 50 and not any(row['cash_sales'] for row in receipts)
    report = env['report.entintados_pdv.branch_cash_cut_pdf']
    data = report._get_report_values(cut.ids)
    assert data['totals']['credit_receipts'] >= 50
    assert 'credit_billed' not in data['totals']
    html, _ = env['ir.actions.report']._render_qweb_html('entintados_pdv.action_branch_cash_cut_pdf', cut.ids)
    assert all(heading.encode() in html for heading in (
        'Método de pago', 'Contado cobrado', 'Abonos a crédito',
        'Anticipos recibidos', 'Devoluciones', 'Total neto',
    ))
    summary = html_parser.fromstring(html).xpath('//table[thead/tr/th[1][normalize-space()="Método de pago"]]')[0]
    headings = [cell.text_content().strip() for cell in summary.xpath('./thead/tr/th')]
    printed_rows = summary.xpath('./tbody/tr')
    assert len(printed_rows) == 2
    for printed_row in printed_rows:
        cells = [cell.text_content() for cell in printed_row.xpath('./td')]
        assert len(cells) == len(headings)
        printed = dict(zip(headings[1:], (
            float(''.join(char for char in cell if char.isdigit() or char in '.-')) for cell in cells[1:])))
        assert printed == {
            'Contado cobrado': 0, 'Abonos a crédito': 50, 'Anticipos recibidos': 0,
            'Devoluciones': 0, 'Total neto': 50,
        }, printed
    assert cut.action_print_cut()['url'].startswith(f'/report/pdf/entintados_pdv.branch_cash_cut_pdf/{cut.id}?')
    pdf, kind = render_offline_pdf(env['ir.actions.report'], 'entintados_pdv.action_branch_cash_cut_pdf', cut.ids)
    assert kind == 'pdf' and pdf.startswith(b'%PDF')
    detail_ref = 'entintados_pdv.action_branch_cash_cut_detail_pdf'
    detail_html, _ = env['ir.actions.report']._render_qweb_html(detail_ref, cut.ids)
    assert invoice.name.encode() in detail_html and b'Subtotal neto' in detail_html
    assert b'Tipo de pago' in detail_html and 'Crédito'.encode() in detail_html
    assert b'cash_cut_payments' in detail_html and b'Contado cobrado' not in detail_html
    assert b'Cash cut test service' not in detail_html
    detail_pdf, kind = render_offline_pdf(env['ir.actions.report'], detail_ref, cut.ids)
    assert kind == 'pdf' and detail_pdf.startswith(b'%PDF')
    cut.include_sale = False
    cut.action_open_cut()
    assert not env['branch.cash.cut.line'].search_count(invoice_lines)
    cut.include_pos = False
    try:
        cut.action_print_cut()
    except UserError:
        pass
    else:
        raise AssertionError('Se permitió imprimir sin seleccionar orígenes')
    menu = env.ref('entintados_pdv.menu_branch_cash_cut')
    assert menu.parent_id == env.ref('entintados_pdv.menu_osel_reports')
    assert menu.parent_id.parent_id == env.ref('account.menu_finance_reports')
    cr.rollback()
    print('OK: dos abonos, contado y crédito separados, filtro de origen, menú de Reportes y PDF general y detallado.')
