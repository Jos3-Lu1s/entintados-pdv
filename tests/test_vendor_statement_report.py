from collections import defaultdict
from io import BytesIO
from unittest.mock import patch

from freezegun import freeze_time
from openpyxl import load_workbook

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError
from odoo.tests import tagged


class VendorStatementCommon(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Con Contabilidad instalada los pagos pueden quedar sin asiento; se fija para no depender de ese módulo.
        cls.startClassPatcher(patch.object(
            cls.env.registry['account.move'], '_get_invoice_in_payment_state', lambda self: 'in_payment'))
        cls.company = cls.env.company
        cls.company.account_fiscal_country_id = cls.env.ref('base.us')
        cls.report = cls.env.ref('entintados_pdv.vendor_invoice_detail_report')
        cls.supplier = cls.env['res.partner'].create({'name': 'Statement supplier', 'phone': '5551234567'})
        cls.payable = cls.supplier.property_account_payable_id
        cls.expense = cls.company_data['default_account_expense']
        cls.outstanding = cls.env['account.account'].create({
            'name': 'Statement outstanding', 'code': 'VSTOUT', 'account_type': 'asset_current',
            'reconcile': True, 'company_ids': [Command.set(cls.company.ids)],
        })
        cls.bank = cls.company_data['default_journal_bank']
        cls.method = cls.bank.outbound_payment_method_line_ids[:1]
        (cls.method | cls.bank.inbound_payment_method_line_ids[:1]).payment_account_id = cls.outstanding
        cls.unposted_bank = cls.bank.copy({'name': 'Statement unposted', 'code': 'VSTUN'})
        cls.unposted_method = cls.unposted_bank.outbound_payment_method_line_ids[:1]
        cls.unposted_method.payment_account_id = False

    def _bill(self, amount, date, move_type='in_invoice', partner=None, currency=None):
        return self._create_invoice(
            move_type=move_type, partner_id=partner or self.supplier, invoice_date=date, date=date,
            currency_id=currency or self.company.currency_id, post=True,
            invoice_line_ids=[Command.create({
                'name': 'Purchase', 'price_unit': amount, 'account_id': self.expense.id,
                'tax_ids': [Command.clear()],
            })],
        )

    def _payment(self, amount, date, bills=None, currency=None, method=None, **values):
        method = method or self.method
        payment = self.env['account.payment'].create({
            'payment_type': 'outbound', 'partner_type': 'supplier', 'partner_id': self.supplier.id,
            'journal_id': method.journal_id.id, 'payment_method_line_id': method.id,
            'amount': amount, 'date': date, 'currency_id': (currency or self.company.currency_id).id,
            **values,
        })
        if bills:
            payment.invoice_ids = bills
        payment.action_post()
        if bills and payment.move_id:
            self._reconcile(payment.move_id, bills)
        return payment

    def _reconcile(self, *moves):
        lines = self.env['account.move.line'].union(*(move.line_ids for move in moves))
        lines.filtered(lambda line: line.account_type == 'liability_payable' and not line.reconciled).reconcile()

    def _entry(self, journal, date, amount, account):
        """Asiento que carga la cuenta por pagar del proveedor."""
        move = self.env['account.move'].create({
            'journal_id': journal.id, 'date': date,
            'line_ids': [
                Command.create({'account_id': self.payable.id, 'partner_id': self.supplier.id, 'debit': amount}),
                Command.create({'account_id': account.id, 'credit': amount}),
            ],
        })
        move.action_post()
        return move

    def _options(self, date_from='2026-11-01', date_to='2026-11-30', partners=None, report=None, **options):
        report = report or self.report
        return report.get_options({
            'selected_variant_id': report.id,
            'date': {'date_from': date_from, 'date_to': date_to, 'mode': 'range', 'filter': 'custom'},
            'unfold_all': True,
            'partner_ids': (self.supplier if partners is None else partners).ids,
            **options,
        })

    def _lines(self, *args, **kwargs):
        return self.report._get_lines(self._options(*args, **kwargs))

    def _values(self, line):
        return {column['expression_label']: column['no_format'] for column in line['columns']}

    def _blocks(self, lines, name='Statement supplier'):
        return [line for line in lines if line['level'] == 2 and name in line['name']]

    def _summary(self, lines, label):
        """Importe de un renglón del total; con un solo bloque equivale al estado de cuenta del proveedor."""
        line = next((
            line for line in lines if line['name'] == label and 'o_vendor_statement_' in line.get('class', '')
        ), None)
        self.assertTrue(line, f'Falta el renglón {label}')
        return self._values(line)['balance']

    def _document(self, lines, record):
        """Renglón propio del documento, no el que aparece debajo de otro."""
        return next((
            line for line in lines
            if line['level'] == 4 and self.report._get_model_info_from_id(line['id']) == (record._name, record.id)
        ), None)

    def _document_values(self, lines, record):
        line = self._document(lines, record)
        self.assertTrue(line, f'Falta el documento {record.display_name}')
        return self._values(line)

    def _applied(self, lines, parent, record):
        parent_line = self._document(lines, parent)
        self.assertTrue(parent_line, f'Falta el documento {parent.display_name}')
        line = next((
            line for line in lines if line.get('parent_id') == parent_line['id']
            and self.report._get_model_info_from_id(line['id']) == (record._name, record.id)
        ), None)
        self.assertTrue(line, f'{record.display_name} no aparece debajo de {parent.display_name}')
        return self._values(line)


@tagged('post_install', '-at_install')
class TestVendorStatementReport(VendorStatementCommon):
    """Los mismos casos en los dos reportes: juntos explican lo que se debe al proveedor."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reports = cls.report | cls.env.ref('entintados_pdv.vendor_payment_detail_report')

    def _lines(self, *args, **kwargs):
        return [line for report in self.reports
                for line in report._get_lines(self._options(*args, report=report, **kwargs))]

    def _totals(self, lines):
        """Total de Facturas y total de Pagos y anticipos, en casos con una sola moneda."""
        totals = [self._values(line) for line in lines if line['level'] == 1]
        bills = [values for values in totals if 'amount' in values]
        payments = [values for values in totals if 'amount' not in values]
        self.assertLessEqual(max(len(bills), len(payments)), 1)
        return bills[0] if bills else defaultdict(float), payments[0] if payments else defaultdict(float)

    def _closing(self, lines):
        bills, payments = self._totals(lines)
        return (bills['balance'] or 0) - (payments['balance'] or 0)

    def assertStatement(self, lines, opening, bills, credit_notes, payments, closing):
        """`opening` es el importe de las facturas anteriores que seguían abiertas al inicio del período."""
        bill_total, payment_total = self._totals(lines)
        rows = [self._values(line) for line in lines if line['level'] == 4]
        # En Facturas solo las facturas llevan vencimiento.
        notes = sum(row['credit_note'] or 0 for row in rows if 'due' in row and not row['due'])
        self.assertEqual(
            [bill_total['amount'] or 0, notes, (payment_total['paid'] or 0) + (payment_total['advance'] or 0)],
            [opening + bills, credit_notes, payments],
        )
        self.assertAlmostEqual(self._closing(lines), closing, 2)

    def _ledger(self, partner, date_to):
        """Saldo por moneda según los apuntes; lo aplicado entre monedas pasa a la del documento que saldó."""
        ledger = defaultdict(float)
        lines = self.env['account.move.line'].search([
            ('partner_id.commercial_partner_id', '=', partner.id), ('account_type', '=', 'liability_payable'),
            ('parent_state', '=', 'posted'), ('date', '<=', date_to),
        ])
        for line in lines:
            ledger[line.currency_id] -= line.amount_currency
        for partial in (lines.matched_debit_ids | lines.matched_credit_ids):
            debit, credit = partial.debit_move_id, partial.credit_move_id
            if (debit.currency_id == credit.currency_id or str(partial.max_date) > date_to
                    or {debit.parent_state, credit.parent_state} != {'posted'}):
                continue
            debit_is_target = (debit.move_id.move_type, credit.move_id.move_type) in (
                ('in_refund', 'entry'), ('in_invoice', 'entry'))
            source = credit if debit_is_target else debit
            if source in lines:
                sign = -1 if debit_is_target else 1
                ledger[debit.currency_id] += sign * partial.debit_amount_currency
                ledger[credit.currency_id] -= sign * partial.credit_amount_currency
        return {currency: currency.round(amount) for currency, amount in ledger.items() if currency.round(amount)}

    def assertReportsMatchLedger(self, date_from, date_to, partners=None):
        """Saldo al corte de Facturas menos lo que falta por aplicar en Pagos y anticipos."""
        partners = partners or self.supplier
        currencies = self.env['res.currency'].with_context(active_test=False).search([])
        differences = [defaultdict(float), defaultdict(float)]
        for report, sign in zip(self.reports, (1, -1)):
            for line in report._get_lines(self._options(date_from, date_to, partners, report=report)):
                if line['level'] > 2:
                    continue
                model, record_id = report._get_model_info_from_id(line['id'])
                if line['level'] == 2:
                    self.assertEqual(model, 'res.partner')
                    currency = currencies.filtered(lambda item: item.name == line['name'].rsplit(' ', 1)[1])
                    key = (record_id, currency)
                else:
                    key = currencies.browse(record_id)
                differences[line['level'] == 1][key] += sign * (self._values(line)['balance'] or 0)
        expected = {(partner.id, currency): amount for partner in partners
                    for currency, amount in self._ledger(partner, date_to).items()}
        totals = defaultdict(float)
        for (_partner_id, currency), amount in expected.items():
            totals[currency] += amount
        for found, ledger in zip(differences, (expected, totals)):
            for key in {*found, *ledger}:
                self.assertAlmostEqual(found.get(key, 0), ledger.get(key, 0), 2, f'{key} {date_from} {date_to}')
        return expected

    def _after_pending(self, lines):
        """Lo que quedaría por pagar cuando se contabilicen los pagos sin asiento."""
        return self._closing(lines) - (self._totals(lines)[1]['in_process'] or 0)

    def _statements(self, date_from='2026-11-01', date_to='2026-11-30'):
        """Movimientos del proveedor por moneda, con sus documentos, comprobando que cuadren."""
        details = self.env['account.vendor.statement.report.handler']._statement_details(
            self._options(date_from, date_to))
        blocks = {}
        for (partner_id, currency_id), items in details.items():
            self.assertEqual(partner_id, self.supplier.id)
            block = dict.fromkeys(('bill', 'credit_note', 'payment', 'advance', 'other'), 0)
            block['in_process'] = sum(item['amount'] for item in items if item['kind'] == 'pending')
            block['documents'] = [item for item in items if item['kind'] != 'pending']
            for item in block['documents']:
                self.assertAlmostEqual(
                    item['amount'] + sum(applied['amount'] for applied in item['applications']), item['balance'], 2)
                # Lo que llega de otra moneda es un movimiento del período en que se aplica.
                if item['kind'] != 'counterpart' and (str(item['date']) >= date_from or item['original']):
                    block['other' if item['kind'] == 'transfer' else item['kind']] += item['amount']
            block['closing'] = sum(item['balance'] for item in block['documents'])
            block['opening'] = block['closing'] - sum(
                block[key] for key in ('bill', 'credit_note', 'payment', 'advance', 'other'))
            blocks[self.env['res.currency'].browse(currency_id)] = block
        ledger = self.assertReportsMatchLedger(date_from, date_to)
        for currency in {*blocks, *(currency for _partner, currency in ledger)}:
            self.assertAlmostEqual(
                blocks[currency]['closing'] if currency in blocks else 0,
                ledger.get((self.supplier.id, currency), 0), 2)
        return blocks

    def test_statement_matches_ledger_across_periods(self):
        euro = self.setup_other_currency('EUR', rates=[
            ('2026-01-01', 0.05), ('2026-11-10', 0.04), ('2026-12-01', 0.0625),
        ])
        opening = self._entry(self.company_data['default_journal_misc'], '2026-09-01', -700, self.expense)
        september = self._bill(500, '2026-09-10')
        self._payment(300, '2026-10-05', september)
        cancelled = self._payment(90, '2026-10-06', september)
        cancelled.action_draft()
        cancelled.action_cancel()
        bill = self._bill(1160, '2026-11-05')
        credit = self._bill(160, '2026-11-12', 'in_refund')
        self._reconcile(bill, credit)
        self._payment(1500, '2026-11-20', september | bill)
        self._entry(self.company_data['default_journal_misc'], '2026-11-25', 45, self.expense)
        foreign = self._bill(100, '2026-10-15', currency=euro)
        self._payment(40, '2026-11-15', foreign, currency=euro)
        self._payment(1200, '2026-11-18', foreign)
        self._payment(5, '2026-12-10', foreign, currency=euro)
        self.assertTrue(opening)

        previous = {}
        for date_from, date_to in (
            ('2026-09-01', '2026-09-30'), ('2026-10-01', '2026-10-31'),
            ('2026-11-01', '2026-11-30'), ('2026-12-01', '2026-12-31'),
        ):
            with self.subTest(period=date_from):
                blocks = self._statements(date_from, date_to)
                for currency, closing in previous.items():
                    self.assertAlmostEqual(blocks[currency]['opening'] if currency in blocks else 0, closing, 2)
                previous = {currency: block['closing'] for currency, block in blocks.items()}
        november = self._statements()[self.company.currency_id]
        self.assertEqual(
            [november[key] for key in ('opening', 'bill', 'credit_note', 'payment', 'other', 'closing')],
            [900, 1160, -160, -1500, -45, 355],
        )
        # 1,200 a 0.04 cubren 48; la diferencia con el tipo de cambio de la factura no reduce lo pagado.
        moved = next(item for item in self._statements()[euro]['documents'] if item['original'])
        self.assertEqual((moved['original'], moved['amount']), ([self.company.currency_id.id, 1200], -48))

    def test_reports_together_match_ledger(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05), ('2026-11-10', 0.04)])
        other = self.env['res.partner'].create({'name': 'Statement other', 'phone': '5557654321'})
        company_currency = self.company.currency_id
        september = self._bill(500, '2026-09-10')
        advance = self._payment(900, '2026-10-05', is_supplier_prepayment=True)
        self._reconcile(advance.move_id, september)
        foreign = self._bill(100, '2026-10-15', currency=euro)
        self._reconcile(advance.move_id, foreign)
        november = self._bill(1160, '2026-11-05')
        self._payment(560, '2026-11-08', november)
        self._reconcile(november, self._bill(700, '2026-11-12', 'in_refund'))
        self._payment(100, '2026-11-20', method=self.bank.inbound_payment_method_line_ids[:1], payment_type='inbound')
        self._entry(self.company_data['default_journal_misc'], '2026-11-25', 45, self.expense)
        self._payment(70, '2026-11-26', november, method=self.unposted_method)
        for currency, amount in ((company_currency, 300), (euro, 8)):
            bill = self._bill(amount, '2026-11-15', currency=currency)
            self._reconcile(self._payment(300, '2026-11-18', partner_id=other.id).move_id, bill)
        self._payment(30, '2026-12-10', foreign, currency=euro)
        found = {}
        for date_from, date_to in (
            ('2026-09-01', '2026-09-30'), ('2026-10-01', '2026-10-31'), ('2026-11-01', '2026-11-15'),
            ('2026-11-01', '2026-11-30'), ('2026-12-01', '2026-12-31'), ('2026-01-01', '2026-12-31'),
        ):
            with self.subTest(period=(date_from, date_to)):
                found[date_from, date_to] = self.assertReportsMatchLedger(
                    date_from, date_to, self.supplier | other)
        self.assertEqual(found['2026-09-01', '2026-09-30'], {(self.supplier.id, company_currency): 500})
        # El mismo corte da el mismo saldo, sin importar en qué fecha empiece el período.
        self.assertEqual(found['2026-12-01', '2026-12-31'], found['2026-01-01', '2026-12-31'])
        self.assertEqual({partner for partner, _currency in found['2026-11-01', '2026-11-30']},
                         {self.supplier.id, other.id})

    def test_statement_moves_payment_applied_in_other_currency(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        company_currency = self.company.currency_id
        payment = self._payment(2000, '2026-10-20')
        october = self._statements('2026-10-01', '2026-10-31')
        self.assertEqual(october[company_currency]['closing'], -2000)
        bill = self._bill(100, '2026-11-05', currency=euro)
        self._reconcile(payment.move_id, bill)
        blocks = self._statements()
        source, target = blocks[company_currency], blocks[euro]
        self.assertEqual([source[key] for key in ('opening', 'payment', 'other', 'closing')], [-2000, 0, 2000, 0])
        self.assertEqual([target[key] for key in ('opening', 'bill', 'payment', 'closing')], [0, 100, -100, 0])
        moved = next(item for item in target['documents'] if item['move_id'] == payment.move_id.id)
        self.assertEqual(moved['original'], [company_currency.id, 2000])
        self.assertFalse(self._statements('2026-12-01', '2026-12-31'))

    def test_statement_moves_earlier_payment_with_exchange_difference(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05), ('2026-10-15', 0.04)])
        company_currency = self.company.currency_id
        bills = self._bill(20, '2026-10-01', currency=euro) | self._bill(30, '2026-10-02', currency=euro)
        payment = self._payment(1250, '2026-10-20')
        misc = self._bill(10, '2026-11-05', currency=euro)
        for bill in bills:
            self._reconcile(payment.move_id, bill)
        self._reconcile(payment.move_id, misc)
        # 1,250 a 0.04 cubren las dos facturas de octubre. La diferencia cambiaria de 250 se registra al cierre
        # del mes: hasta entonces esa parte del pago sigue sin aplicar.
        for date_from, date_to, billed, paid, unapplied in (
            ('2026-10-01', '2026-10-25', 50, -50, -250), ('2026-10-26', '2026-10-31', 0, 0, 0),
            ('2026-10-01', '2026-10-31', 50, -50, 0), ('2026-11-01', '2026-11-30', 10, 0, 0),
        ):
            with self.subTest(period=(date_from, date_to)):
                blocks = self._statements(date_from, date_to)
                for currency, expected in ((euro, (billed, paid)), (company_currency, (0, unapplied))):
                    block = blocks.get(currency, {})
                    for key, amount in zip(('bill', 'payment'), expected):
                        self.assertAlmostEqual(block.get(key, 0), amount, 2, f'{currency.name} {key}')
                self.assertAlmostEqual(blocks.get(company_currency, {}).get('closing', 0), unapplied, 2)
        self.assertFalse(blocks.get(company_currency, {}).get('closing'))

    def test_balance_is_computed_at_cutoff(self):
        bill = self._bill(1160, '2026-11-05')
        self._payment(500, '2026-11-10', bill)
        self._payment(660, '2026-12-05', bill)
        november = self._lines()
        self.assertEqual(self._document_values(november, bill)['balance'], 660)
        self.assertEqual(self._document_values(november, bill)['paid'], 500)
        december = self._lines('2026-12-01', '2026-12-31')
        self.assertEqual(self._document_values(december, bill)['balance'], 0)

    def test_unposted_payment_is_shown_apart(self):
        bill = self._bill(1000, '2026-11-05')
        payment = self._payment(1000, '2026-11-10', bill, method=self.unposted_method)
        self.assertFalse(payment.move_id)
        self.assertEqual(payment.state, 'in_process')
        lines = self._lines()
        values = self._document_values(lines, bill)
        self.assertEqual((values['balance'], values['in_process']), (1000, 1000))
        self.assertFalse(values['paid'])
        self.assertStatement(lines, 0, 1000, 0, 0, 1000)
        self.assertEqual(self._after_pending(lines), 0)
        self.assertEqual(self._applied(lines, payment, bill)['in_process'], 1000)

    def test_credit_notes_applied_and_open(self):
        bill = self._bill(1000, '2026-11-05')
        applied = self._bill(400, '2026-11-10', 'in_refund')
        self._reconcile(bill, applied)
        unapplied = self._bill(300, '2026-11-12', 'in_refund')
        future = self._bill(50, '2026-12-02', 'in_refund')
        lines = self._lines()
        values = self._document_values(lines, bill)
        self.assertEqual((values['credit_note'], values['balance']), (400, 600))
        self.assertEqual(self._applied(lines, bill, applied)['credit_note'], 400)
        self.assertEqual(self._applied(lines, applied, bill)['credit_note'], 400)
        self.assertEqual(self._document_values(lines, unapplied)['balance'], -300)
        self.assertFalse(self._document(lines, future))
        self.assertStatement(lines, 0, 1000, 700, 0, 300)

    def test_unapplied_advance_shows_available_amount(self):
        advance = self._payment(2000, '2026-11-03', is_supplier_prepayment=True)
        bill = self._bill(3000, '2026-11-05')
        lines = self._lines()
        self.assertEqual(self._document_values(lines, bill)['balance'], 3000)
        values = self._document_values(lines, advance)
        self.assertEqual((values['advance'], values['balance']), (2000, 2000))
        self.assertStatement(lines, 0, 3000, 0, 2000, 1000)

    def test_direct_bank_entry_settles_bill(self):
        bill = self._bill(1000, '2026-11-05')
        entry = self._entry(self.bank, '2026-11-15', 1000, self.outstanding)
        self._reconcile(bill, entry)
        lines = self._lines()
        self.assertEqual(self._applied(lines, bill, entry)['paid'], 1000)
        self.assertEqual(self._document_values(lines, bill)['balance'], 0)
        self.assertStatement(lines, 0, 1000, 0, 1000, 0)

    def test_supplier_refund_reduces_payments(self):
        bill = self._bill(1000, '2026-11-05')
        self._payment(1000, '2026-11-10', bill)
        credit = self._bill(250, '2026-11-15', 'in_refund')
        refund = self._payment(
            250, '2026-11-20', credit, method=self.bank.inbound_payment_method_line_ids[:1],
            payment_type='inbound',
        )
        lines = self._lines()
        self.assertEqual(self._document_values(lines, refund)['paid'], -250)
        self.assertStatement(lines, 0, 1000, 250, 750, 0)

    def test_payment_covers_bills_of_two_periods(self):
        september = self._bill(500, '2026-09-10')
        november = self._bill(1000, '2026-11-05')
        payment = self._payment(1500, '2026-11-20', september | november)
        lines = self._lines()
        self.assertStatement(lines, 500, 1000, 0, 1500, 0)
        self.assertEqual(self._document_values(lines, september)['balance'], 0)
        self.assertEqual(self._applied(lines, payment, september)['paid'], 500)
        self.assertEqual(self._applied(lines, payment, november)['paid'], 1000)

    def test_category_and_draft_filters(self):
        category = self.env['res.partner.category'].create({'name': 'Statement category'})
        other = self.env['res.partner'].create({'name': 'Other supplier', 'phone': '5557654321'})
        self.supplier.category_id = category
        self._bill(100, '2026-11-05')
        self._bill(200, '2026-11-05', partner=other)
        lines = self._lines(partners=self.env['res.partner'], partner_categories=category.ids)
        self.assertTrue(self._blocks(lines))
        self.assertFalse(self._blocks(lines, 'Other supplier'))
        self.assertFalse(self.report.filter_show_draft)

    def test_menu_matches_report_access(self):
        menu = self.env.ref('entintados_pdv.menu_vendor_invoice_detail_report')
        Report = self.env['account.report']
        for group, allowed in (
            ('account.group_account_invoice', False), ('account.group_account_basic', True),
            ('account.group_account_readonly', True), ('account.group_account_manager', True),
        ):
            user = self.env['res.users'].create({
                'name': group, 'login': group, 'group_ids': [Command.set([self.env.ref(group).id])],
            })
            with self.subTest(group=group):
                self.assertEqual(menu.id in self.env['ir.ui.menu'].with_user(user)._visible_menu_ids(), allowed)
                self.assertEqual(Report.with_user(user).has_access('read'), allowed)

    def test_payment_in_other_currency_stays_with_its_bill(self):
        foreign = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        bill = self._bill(100, '2026-11-05', currency=foreign)
        payment = self._payment(2000, '2026-11-10', bill)
        lines = self._lines()
        blocks = self._blocks(lines)
        self.assertEqual([block['name'] for block in blocks], ['Statement supplier · EUR'] * 2)
        self.assertStatement(lines, 0, 100, 0, 100, 0)
        self.assertEqual(self._document_values(lines, bill)['balance'], 0)
        values = self._document_values(lines, payment)
        self.assertEqual(values['paid'], 100)
        self.assertIn(f'Pagado con {self.company.currency_id.name} 2,000.00', values['ref'])

    def test_purchase_receipt_is_linked_to_its_payment(self):
        receipt = self._bill(800, '2026-11-05', 'in_receipt')
        payment = self._payment(800, '2026-11-10', receipt)
        lines = self._lines()
        self.assertEqual(self._applied(lines, payment, receipt)['paid'], 800)
        self.assertEqual(self._document_values(lines, receipt)['balance'], 0)

    def test_bill_details_at_cutoff(self):
        settled = self._bill(70, '2026-09-01')
        self._payment(70, '2026-09-15', settled)
        overdue = self._bill(300, '2026-10-01')
        overdue_line = overdue.line_ids.filtered(lambda line: line.account_type == 'liability_payable')
        overdue_line.date_maturity = '2026-11-20'
        late = self._create_invoice(
            move_type='in_invoice', partner_id=self.supplier, invoice_date='2026-10-28', date='2026-11-03', post=True,
            currency_id=self.company.currency_id,
            invoice_line_ids=[Command.create({
                'name': 'Purchase', 'price_unit': 100, 'account_id': self.expense.id, 'tax_ids': [Command.clear()],
            })],
        )
        october = self._lines('2026-10-01', '2026-10-31')
        self.assertFalse(self._document(october, late))
        lines = self._lines()
        self.assertFalse(self._document(lines, settled))
        values = self._document_values(lines, overdue)
        self.assertEqual(str(values['due']), '2026-11-20')
        self.assertIn('10', values['ref'])
        self.assertIn('Vencida hace', values['ref'])
        self.assertIn('Fecha contable', self._document_values(lines, late)['ref'])
        self.assertNotIn('Vencida', self._document_values(self._lines(date_to='2026-11-20'), overdue)['ref'])
        self.assertStatement(lines, 300, 100, 0, 0, 400)

    def test_other_movements_are_listed_with_bills(self):
        bill = self._bill(1000, '2026-11-05')
        self.assertNotIn('Otros movimientos', [line['name'] for line in self._lines()])
        entry = self._entry(self.company_data['default_journal_misc'], '2026-11-10', 60, self.expense)
        self._reconcile(bill, entry)
        lines = self._lines()
        self.assertIn('Otros movimientos', [line['name'] for line in lines])
        self.assertEqual(self._document_values(lines, entry)['amount'], -60)
        self.assertEqual(self._applied(lines, bill, entry)['amount'], -60)
        self.assertEqual(self._document_values(lines, bill)['balance'], 940)
        self.assertStatement(lines, 0, 940, 0, 0, 940)

    def test_each_report_lists_only_its_sections(self):
        bill = self._bill(1000, '2026-11-05')
        self._payment(400, '2026-11-10', bill)
        self._payment(100, '2026-11-12', bill, method=self.unposted_method)
        lines = self._lines()
        bills, payments = self._blocks(lines)
        self.assertEqual(self._values(bills)['balance'], 600)
        self.assertEqual(self._values(payments)['balance'], 0)
        self.assertEqual(
            [line['name'] for line in lines if line.get('class') == 'o_vendor_documents_section'],
            ['Facturas', 'Pagos y anticipos', 'Pagos sin asiento contable'],
        )
        names = [line['name'] for line in lines]
        for label in ('Saldo inicial', 'Saldo final', 'Por pagar después de pagos en proceso'):
            self.assertNotIn(label, names)

    def test_lines_are_unique_and_expand_one_by_one(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        early = self._payment(3000, '2026-10-20')
        for amount in (100, 20):
            self._reconcile(early.move_id, self._bill(amount, '2026-11-05', currency=euro))
        bill = self._bill(500, '2026-11-06')
        self._reconcile(early.move_id, bill)
        for report, transfers in zip(self.reports, (0, 2)):
            with self.subTest(report=report.name):
                lines = report._get_lines(self._options(report=report))
                self.assertEqual(len(lines), len({line['id'] for line in lines}))
                self.assertEqual(sum('Aplicado en otra moneda' in line['name'] for line in lines), transfers)
                options = self._options(report=report, unfold_all=False)
                blocks = self._blocks(report._get_lines(options))
                self.assertEqual(len(blocks), 2)
                for block in blocks:
                    expanded = report.get_expanded_lines(
                        options, block['id'], None, block['expand_function'], None, 0, None)
                    self.assertEqual(
                        [line['id'] for line in expanded],
                        [line['id'] for line in lines if line['id'].startswith(block['id'] + '|')],
                    )

    def test_statement_respects_companies_and_access(self):
        self._bill(500, '2026-11-05')
        options = self._options()
        other_company = self.env['res.company'].create({'name': 'Statement other company'})
        handler = self.env['account.vendor.statement.report.handler']
        self.assertTrue(handler._statement_details(options))
        for login, group, expected in (
            ('statement_other', 'account.group_account_basic', {}), ('statement_basic', 'base.group_user', None),
        ):
            user = self.env['res.users'].create({
                'name': login, 'login': login, 'company_id': other_company.id,
                'company_ids': [Command.set(other_company.ids)],
                'group_ids': [Command.set([self.env.ref(group).id])],
            })
            # Opciones que siguen pidiendo la compañía original, a la que el usuario no pertenece.
            restricted = handler.with_user(user).with_company(other_company)
            with self.subTest(group=group):
                if expected is None:
                    with self.assertRaises(AccessError):
                        restricted._statement_details(options)
                else:
                    self.assertEqual(restricted._statement_details(options), expected)

    def test_pending_payments_never_exceed_bill_balance(self):
        first = self._bill(1000, '2026-10-05')
        second = self._bill(400, '2026-11-05')
        self._payment(300, '2026-11-06', first)
        one = self._payment(500, '2026-10-20', first, method=self.unposted_method)
        two = self._payment(800, '2026-11-20', first | second, method=self.unposted_method)
        self._payment(50, '2026-12-01', second, method=self.unposted_method)
        lines = self._lines()
        self.assertStatement(lines, 1000, 400, 0, 300, 1100)
        self.assertEqual(self._document_values(lines, first)['in_process'], 700)
        self.assertEqual(self._document_values(lines, second)['in_process'], 400)
        self.assertEqual(self._document_values(lines, one)['in_process'], 500)
        self.assertEqual(self._applied(lines, two, first)['in_process'], 200)
        self.assertEqual(self._applied(lines, two, second)['in_process'], 400)
        two_line = self._document(lines, two)
        unapplied = next(line for line in lines
                         if line.get('parent_id') == two_line['id'] and line['name'] == 'Sin factura ligada')
        self.assertEqual(self._values(unapplied)['in_process'], 200)
        self.assertEqual(self._after_pending(lines), -200)

    def test_pending_payments_of_two_contacts_share_the_bill(self):
        other = self.env['res.partner'].create({'name': 'Statement other', 'phone': '5557654321'})
        bill = self._bill(1000, '2026-11-05')
        moved = self._payment(800, '2026-11-06', bill, method=self.unposted_method)
        moved.action_draft()
        moved.partner_id = other
        moved.action_post()
        own = self._payment(800, '2026-11-07', bill, method=self.unposted_method)
        self.assertEqual((moved.invoice_ids, moved.partner_id), (bill, other))
        for partners in (self.supplier | other, self.supplier):
            with self.subTest(partners=partners.mapped('name')):
                lines = self._lines(partners=partners)
                self.assertEqual(self._document_values(lines, bill)['in_process'], 1000)
                self.assertEqual(self._values(self._blocks(lines)[0])['in_process'], 1000)
                self.assertEqual(self._applied(lines, own, bill)['in_process'], 200)
                self.assertEqual(bool(self._document(lines, moved)), other in partners)
        for report in self.reports:
            options = self._options(partners=self.supplier | other, report=report, unfold_all=False)
            lines = report._get_lines(self._options(partners=self.supplier | other, report=report))
            for block in (line for line in report._get_lines(options) if line['level'] == 2):
                expanded = report.get_expanded_lines(
                    options, block['id'], None, block['expand_function'], None, 0, None)
                self.assertEqual(
                    [(line['id'], self._values(line)) for line in expanded],
                    [(line['id'], self._values(line)) for line in lines if line['id'].startswith(block['id'] + '|')],
                )

    def test_pending_payment_uses_group_amounts(self):
        first = self._bill(1000, '2026-10-05')
        second = self._bill(1000, '2026-11-05')
        payment = self._payment(600, '2026-11-20', first | second, method=self.unposted_method)
        group = self.env['vendor.payment.group'].create({
            'line_ids': [
                Command.create({'invoice_id': first.id, 'selected': True, 'amount_to_pay': 100}),
                Command.create({'invoice_id': second.id, 'selected': True, 'amount_to_pay': 500}),
            ],
        })
        group._mark_registered(payment)
        lines = self._lines()
        self.assertEqual(self._applied(lines, payment, first)['in_process'], 100)
        self.assertEqual(self._applied(lines, payment, second)['in_process'], 500)
        self.assertIn(group.name, self._document_values(lines, payment)['ref'])

    def test_pending_payment_in_other_currency_and_without_bill(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        company_currency = self.company.currency_id
        bill = self._bill(100, '2026-11-05', currency=euro)
        self._payment(2500, '2026-11-10', bill, method=self.unposted_method)
        blocks = self._statements()
        self.assertEqual(blocks[euro]['in_process'], 100)
        self.assertEqual(blocks[euro]['closing'], 100)
        self.assertEqual(blocks[company_currency]['in_process'], 500)
        self.assertEqual(blocks[company_currency]['closing'], 0)
        self.assertTrue(self._lines())

    def test_posted_payment_in_process_counts_as_payment(self):
        bill = self._bill(1000, '2026-11-05')
        payment = self._payment(1000, '2026-11-10', bill)
        self.assertEqual(payment.state, 'in_process')
        lines = self._lines()
        self.assertStatement(lines, 0, 1000, 0, 1000, 0)
        self.assertFalse(self._document_values(lines, payment)['in_process'])
        self.assertNotIn('Pagos sin asiento contable', [line['name'] for line in lines])

    def test_invoiced_advance_is_informative(self):
        account = self.env['account.account'].create({
            'name': 'Statement supplier advances', 'code': 'VSTADV', 'account_type': 'asset_current',
            'reconcile': True, 'company_ids': [Command.set(self.company.ids)],
        })
        self.company.supplier_advance_account_id = account
        label = 'Anticipos facturados por aplicar (informativo, sin impuestos)'

        def document(move_type, amount, date):
            return self._create_invoice(
                move_type=move_type, partner_id=self.supplier, invoice_date=date, date=date, post=True,
                currency_id=self.company.currency_id,
                invoice_line_ids=[Command.create({
                    'name': 'Advance', 'price_unit': amount, 'account_id': account.id,
                    'tax_ids': [Command.set(self.tax_purchase_a.ids)],
                })],
            )

        advance = document('in_invoice', 1000, '2026-11-05')
        self._payment(advance.amount_total, '2026-11-06', advance)
        lines = self._lines()
        self.assertGreater(advance.amount_total, 1000)
        self.assertStatement(lines, 0, advance.amount_total, 0, advance.amount_total, 0)
        self.assertEqual(self._summary(lines, label), 1000)
        credit = document('in_refund', 400, '2026-12-05')
        self.assertEqual(self._summary(self._lines(), label), 1000)
        december = self._lines('2026-12-01', '2026-12-31')
        self.assertEqual(self._summary(december, label), 600)
        self.assertEqual(self._closing(december), -credit.amount_total)
        document('in_refund', 600, '2026-12-06')
        self.assertNotIn(label, [line['name'] for line in self._lines('2026-12-01', '2026-12-31')])

    def test_partner_and_category_filters_use_commercial_partner(self):
        first, second = self.env['res.partner.category'].create([{'name': 'Statement A'}, {'name': 'Statement B'}])
        contact = self.env['res.partner'].create({
            'name': 'Statement contact', 'parent_id': self.supplier.id, 'category_id': [Command.set(second.ids)],
        })
        self.supplier.category_id = first
        self._bill(100, '2026-11-05')
        self._bill(50, '2026-11-06', partner=contact)
        everyone = self.env['res.partner']
        for partners, categories, found in (
            (contact, [], True), (everyone, first.ids, True), (everyone, (first | second).ids, True),
            (everyone, second.ids, False), (self.supplier, second.ids, False), (self.supplier, first.ids, True),
        ):
            with self.subTest(partners=partners.name, categories=categories):
                lines = self._lines(partners=partners, partner_categories=categories)
                self.assertEqual(bool(self._blocks(lines)), found)
                if found:
                    self.assertStatement(lines, 0, 150, 0, 0, 150)

    def test_report_opens_for_every_allowed_group(self):
        bill = self._bill(1000, '2026-11-05')
        posted = self._payment(300, '2026-11-10', bill)
        pending = self._payment(200, '2026-11-12', bill, method=self.unposted_method)
        groups = self.env['vendor.payment.group']
        for payment in posted, pending:
            group = groups.create({
                'line_ids': [Command.create({
                    'invoice_id': bill.id, 'selected': True, 'amount_to_pay': payment.amount,
                })],
            })
            group._mark_registered(payment)
            groups |= group
        expected = [(line['name'], self._values(line)) for line in self._lines()]
        for name in ('basic', 'readonly', 'manager'):
            user = self.env['res.users'].create({
                'name': name, 'login': f'statement_{name}', 'company_id': self.company.id,
                'company_ids': [Command.set(self.company.ids)],
                'group_ids': [Command.set([self.env.ref(f'account.group_account_{name}').id])],
            })
            self.env.invalidate_all()
            with self.subTest(group=name):
                lines = [
                    line for report in self.reports.with_user(user).with_company(self.company)
                    for line in report._get_lines(report.get_options(self._options(report=report)))
                ]
                self.assertEqual([(line['name'], self._values(line)) for line in lines], expected)
                references = [self._values(line).get('ref') or '' for line in lines]
                for group in groups:
                    self.assertTrue(any(group.name in reference for reference in references))

    def test_payment_posting_report_shows_journal_items(self):
        report = self.env.ref('entintados_pdv.vendor_payment_posting_report')
        bill = self._bill(1000, '2026-11-05')
        payment = self._payment(400, '2026-11-10', bill)
        self._payment(100, '2026-10-10', bill)
        self._payment(200, '2026-11-12', bill, method=self.unposted_method)
        other = self.env['res.partner'].create({'name': 'Posting other supplier', 'phone': '5557654321'})
        self._payment(50, '2026-11-15', partner_id=other.id)
        group = self.env['vendor.payment.group'].create({
            'line_ids': [Command.create({'invoice_id': bill.id, 'selected': True, 'amount_to_pay': 400})],
        })
        group._mark_registered(payment)
        lines = report._get_lines(report.get_options({
            'selected_variant_id': report.id, 'unfold_all': True,
            'date': {'date_from': '2026-11-01', 'date_to': '2026-11-30', 'mode': 'range', 'filter': 'custom'},
            'partner_ids': (self.supplier | other).ids,
        }))
        currency = self.company.currency_id.name
        self.assertEqual(
            [(line['name'], line['level'], self._values(line)['debit'], self._values(line)['credit'])
             for line in lines if line['level'] < 4],
            [(f'Statement supplier · {currency}', 2, 400, 400), (f'Total Statement supplier · {currency}', 2, 400, 400),
             (f'Posting other supplier · {currency}', 2, 50, 50),
             (f'Total Posting other supplier · {currency}', 2, 50, 50), (f'Total {currency}', 1, 450, 450)],
        )
        items = [self._values(line) for line in lines if line['name'] == payment.name]
        self.assertCountEqual(
            [(item['account'], item['debit'], item['credit'], item['entry'], item['groups']) for item in items],
            [(line.account_id.display_name, line.debit, line.credit, payment.move_id.name, group.name)
             for line in payment.move_id.line_ids],
        )

    @freeze_time('2026-12-28')
    def test_default_period_matches_column_header(self):
        options = self.report.get_options({'selected_variant_id': self.report.id})
        self.assertEqual((options['date']['date_from'], options['date']['date_to']), ('2026-12-01', '2026-12-28'))
        self.assertEqual(options['column_headers'][0][0]['name'], options['date']['string'])
        self.assertEqual(
            options['column_headers'][0][0]['forced_options']['date']['date_to'], options['date']['date_to'])

    def test_xlsx_shows_the_same_amounts(self):
        bill = self._bill(1234567.89, '2026-11-05')
        self._payment(1000000, '2026-11-10', bill)
        self._payment(34567.89, '2026-11-12', bill, method=self.unposted_method)
        for report in self.reports:
            with self.subTest(report=report.name):
                options = self._options(report=report)
                expected = [
                    (line['name'], [round(column['no_format'], 2) for column in line['columns']
                                    if column['figure_type'] == 'monetary' and column['no_format']])
                    for line in report._get_lines(options)
                ]
                content = report.export_to_xlsx(options)['file_content']
                rows = list(load_workbook(BytesIO(content)).active.iter_rows(values_only=True))[-len(expected):]
                self.assertEqual([
                    (row[0].strip(), [round(value, 2) for value in row[1:] if isinstance(value, (int, float)) and value])
                    for row in rows
                ], expected)

    def test_draft_payment_does_not_settle_bill(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        bill = self._bill(1000, '2026-11-05')
        foreign = self._bill(50, '2026-11-05', currency=euro)
        self._payment(1000, '2026-11-10', bill).action_draft()
        self._payment(1000, '2026-11-10', foreign).action_draft()
        self.assertTrue(bill.line_ids.matched_debit_ids)
        for period in (('2026-11-01', '2026-11-30'), ('2026-12-01', '2026-12-31')):
            with self.subTest(period=period):
                self._statements(*period)
                lines = self._lines(*period)
                for document, balance in ((bill, 1000), (foreign, 50)):
                    values = self._document_values(lines, document)
                    self.assertEqual((values['paid'], values['balance']), (0, balance))
        pending = self._payment(400, '2026-12-05', bill, method=self.unposted_method)
        self.assertEqual(
            self._applied(self._lines('2026-12-01', '2026-12-31'), pending, bill)['in_process'], 400)

    def test_offsetting_open_documents_are_listed(self):
        bill = self._bill(500, '2026-10-05')
        advance = self._payment(500, '2026-10-10', is_supplier_prepayment=True)
        lines = self._lines()
        self.assertEqual(self._document_values(lines, bill)['balance'], 500)
        self.assertEqual(self._document_values(lines, advance)['balance'], 500)
        self.assertStatement(lines, 500, 0, 0, 500, 0)
        self._reconcile(bill, advance.move_id)
        self.assertFalse(self._blocks(self._lines()))

    def test_unfolding_does_not_query_each_document(self):
        def count(partner):
            self.env.flush_all()
            self.env.invalidate_all()
            start = self.env.cr.sql_log_count
            self._lines(partners=partner)
            return self.env.cr.sql_log_count - start

        partners = self.env['res.partner'].create([
            {'name': f'Statement batch {index}', 'phone': '5551234567'} for index in range(2)])
        for partner, quantity in zip(partners, (3, 15)):
            for index in range(quantity):
                bill = self._bill(100 + index, '2026-11-05', partner=partner)
                self._payment(100 + index, '2026-11-10', bill, partner_id=partner.id)
        count(partners[0])
        self.assertLessEqual(count(partners[1]), count(partners[0]) + 5)

    def test_opening_does_not_query_each_supplier(self):
        partners = self.env['res.partner'].create([
            {'name': f'Statement supplier {index}', 'phone': '5551234567'} for index in range(12)])
        for partner in partners:
            bill = self._bill(100, '2026-11-05', partner=partner)
            self._payment(60, '2026-11-10', bill, partner_id=partner.id)
        for report in self.reports:
            queries = []
            for selected in (partners[:2], partners[:2], partners):
                options = self._options(partners=selected, report=report, unfold_all=False)
                self.env.flush_all()
                self.env.invalidate_all()
                start = self.env.cr.sql_log_count
                self.assertEqual(len(self._blocks(report._get_lines(options), 'Statement supplier')), len(selected))
                queries.append(self.env.cr.sql_log_count - start)
            with self.subTest(report=report.name):
                self.assertLessEqual(queries[2], queries[1] + 5)

    def _counterparts(self, lines):
        return [(line['name'], self._values(line)['balance']) for line in lines if line['name'].startswith('Conciliado ')
                and line['level'] == 4]

    def test_reconciliation_between_contacts_is_explained(self):
        other = self.env['res.partner'].create({'name': 'Statement other', 'phone': '5557654321'})
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        for currency, amount in ((self.company.currency_id, 1000), (euro, 50)):
            bill = self._bill(amount, '2026-11-05', currency=currency)
            payment = self._payment(1000, '2026-11-10', partner_id=other.id)
            self._reconcile(payment.move_id, bill)
        for period in (('2026-11-01', '2026-11-30'), ('2026-12-01', '2026-12-31')):
            with self.subTest(period=period):
                self._statements(*period)
                self.assertCountEqual(self._counterparts(self._lines(*period)), [
                    ('Conciliado con otro contacto · Statement other', 1000),
                    ('Conciliado con otro contacto · Statement other', 50),
                ])
                self.assertCountEqual(self._counterparts(self._lines(*period, partners=other)), [
                    ('Conciliado con otro contacto · Statement supplier', -1000),
                    ('Conciliado con otro contacto · Statement supplier', -50),
                ])

    def test_branch_reconciled_with_parent_company(self):
        branch = self.env['res.company'].create({'name': 'Statement branch', 'parent_id': self.company.id})
        self.env.user.company_ids |= branch
        payment = self._payment(1000, '2026-11-10')
        self.supplier.with_company(branch).property_account_payable_id = self.payable
        journal = self.env['account.journal'].with_company(branch).create({
            'name': 'Statement branch bills', 'code': 'VSTBR', 'type': 'purchase', 'company_id': branch.id,
        })
        bill = self.env['account.move'].with_company(branch).create({
            'move_type': 'in_invoice', 'journal_id': journal.id, 'partner_id': self.supplier.id,
            'invoice_date': '2026-11-05', 'date': '2026-11-05', 'ref': 'Private reference',
            'invoice_line_ids': [Command.create({
                'name': 'Purchase', 'price_unit': 1000, 'account_id': self.expense.id, 'tax_ids': [Command.clear()],
            })],
        })
        bill.action_post()
        self._reconcile(payment.move_id, bill)
        self.assertEqual(bill.amount_residual, 0)
        user = self.env['res.users'].create({
            'name': 'Statement branch reader', 'login': 'statement_branch_reader',
            'company_id': branch.id, 'company_ids': [Command.set((self.company | branch).ids)],
            'group_ids': [Command.set((
                self.env.ref('base.group_user') | self.env.ref('account.group_account_readonly')).ids)],
        })
        for company, own, applied, balance in ((branch, bill, payment, 1000), (self.company, payment, bill, -1000)):
            with self.subTest(company=company.name):
                self.env.flush_all()
                self.env.invalidate_all()
                lines = []
                for report in self.reports.with_user(user).with_context(allowed_company_ids=company.ids):
                    options = report.get_options({**self._options(report=report), 'companies': []})
                    lines += report._get_lines(options)
                    self.assertTrue(report.export_to_xlsx(options)['file_content'])
                self.assertEqual(self._document_values(lines, own)['balance'], 0)
                line = next(line for line in lines if line['level'] == 8)
                other_company = (self.company | branch) - company
                self.assertIn(applied.name, line['name'])
                self.assertEqual(self._values(line)['ref'], f'Compañía {other_company.name}')
                self.assertNotIn('caret_options', line)
                self.assertEqual(self._counterparts(lines), [
                    (f'Conciliado en otra compañía · {other_company.name}', balance)])
        report = self.report.with_context(allowed_company_ids=(self.company | branch).ids)
        lines = report._get_lines(report.get_options({**self._options(), 'companies': []}))
        self.assertFalse(self._counterparts(lines))
        self.assertEqual(self._document_values(lines, bill)['paid'], 1000)

    def test_every_document_line_opens_its_record(self):
        bill = self._bill(1000, '2026-11-05')
        payment = self._payment(400, '2026-11-10', bill)
        pending = self._payment(300, '2026-11-12', bill, method=self.unposted_method)
        credit = self._bill(100, '2026-11-15', 'in_refund')
        self._reconcile(bill, credit)
        opened = {model: self.env[model] for model in ('account.move', 'account.payment')}
        for report in self.reports:
            options = self._options(report=report)
            caret_options = report._get_caret_options()
            for line in report._get_lines(options):
                for caret in caret_options.get(line.get('caret_options'), []):
                    params = {'line_id': line['id']}
                    if 'action_param' in caret:
                        params['action_param'] = caret['action_param']
                    with self.subTest(line=line['name'], option=caret['name']):
                        action = report.dispatch_report_action(options, caret['action'], params)
                        record = self.env[action['res_model']].browse(action['res_id'])
                        self.assertIn(record.name, line['name'])
                        opened[record._name] |= record
        self.assertEqual(opened, {'account.move': bill | credit, 'account.payment': payment | pending})

    def test_validated_payment_without_entry_stays_visible(self):
        bill = self._bill(1000, '2026-11-05')
        payment = self._payment(1000, '2026-11-10', bill, method=self.unposted_method)
        advance = self._payment(200, '2026-11-12', method=self.unposted_method)
        (payment | advance).action_validate()
        self.assertEqual((payment | advance).mapped('state'), ['paid', 'paid'])
        self.assertFalse((payment | advance).move_id)
        lines = self._lines()
        self.assertStatement(lines, 0, 1000, 0, 0, 1000)
        self.assertEqual(self._document_values(lines, bill)['in_process'], 1000)
        self.assertEqual(self._applied(lines, payment, bill)['in_process'], 1000)
        self.assertIn('Validado sin asiento', self._document_values(lines, payment)['ref'])
        self.assertEqual(self._document_values(lines, advance)['in_process'], 200)

        # Al saldarse la factura por otro medio, el pago validado ya no queda por contabilizar.
        self._reconcile(bill, self._entry(self.bank, '2026-12-05', 1000, self.outstanding))
        december = self._lines('2026-12-01', '2026-12-31')
        self.assertFalse(self._document(december, payment))
        self.assertTrue(self._document(december, advance))
        self.assertEqual(self._applied(self._lines(), payment, bill)['in_process'], 1000)


@tagged('post_install', '-at_install')
class TestVendorBillReport(VendorStatementCommon):
    def assertColumns(self, line, **expected):
        self.assertTrue(line)
        values = self._values(line)
        self.assertEqual({column: values[column] or 0 for column in (
            'untaxed', 'tax', 'amount', 'paid', 'advance', 'credit_note', 'balance', 'in_process',
        )}, {**dict.fromkeys(('untaxed', 'tax', 'amount', 'paid', 'advance', 'credit_note', 'balance', 'in_process'), 0),
             **expected})

    def _total(self, lines, currency=None):
        name = f'Total {(currency or self.company.currency_id).name}'
        return next((line for line in lines if line['name'] == name), None)

    def test_columns_add_listed_documents(self):
        earlier = self._bill(500, '2026-09-10')
        bill = self._bill(1000, '2026-11-05')
        self._payment(1500, '2026-11-20', earlier | bill)
        lines = self._lines()
        expected = {'untaxed': 1500, 'amount': 1500, 'paid': 1500}
        self.assertColumns(self._blocks(lines)[0], **expected)
        self.assertColumns(self._total(lines), **expected)

    def test_applied_credit_note_counts_once(self):
        bill = self._bill(1000, '2026-11-05')
        self._reconcile(bill, self._bill(400, '2026-11-10', 'in_refund'))
        self._bill(300, '2026-11-12', 'in_refund')
        lines = self._lines()
        self.assertColumns(self._blocks(lines)[0], untaxed=1000, amount=1000, credit_note=700, balance=300)

    def test_partially_applied_credit_note_counts_once(self):
        bill = self._bill(100, '2026-11-05')
        self._reconcile(bill, self._bill(250, '2026-11-10', 'in_refund'))
        self.assertColumns(self._blocks(self._lines())[0], untaxed=100, amount=100, credit_note=250, balance=-150)

    def test_payments_are_only_shown_as_applied(self):
        bill = self._bill(1000, '2026-11-05')
        payment = self._payment(300, '2026-11-10', bill)
        advance = self._payment(900, '2026-11-11', is_supplier_prepayment=True)
        self._reconcile(advance.move_id, bill)
        self._payment(80, '2026-11-12')
        lines = self._lines()
        self.assertFalse(self._document(lines, payment))
        self.assertFalse(self._document(lines, advance))
        self.assertEqual(self._applied(lines, bill, payment)['paid'], 300)
        self.assertEqual(self._applied(lines, bill, advance)['advance'], 700)
        self.assertColumns(self._blocks(lines)[0], untaxed=1000, amount=1000, paid=300, advance=700)

    def test_supplier_with_only_payments_is_not_listed(self):
        self._payment(2000, '2026-11-03', is_supplier_prepayment=True)
        self._payment(50, '2026-11-03', method=self.unposted_method)
        self.assertFalse(self._lines())

    def test_in_process_only_counts_linked_amount(self):
        self._payment(1200, '2026-11-10', self._bill(1000, '2026-11-05'), method=self.unposted_method)
        self.assertColumns(
            self._blocks(self._lines())[0], untaxed=1000, amount=1000, balance=1000, in_process=1000)

    def test_earlier_credit_note_applied_in_other_currency(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        credit = self._bill(2000, '2026-10-20', 'in_refund')
        self._reconcile(credit, self._bill(100, '2026-11-05', currency=euro))
        lines = self._lines()
        blocks = {line['name'].rsplit(' ', 1)[1]: line for line in self._blocks(lines)}
        self.assertColumns(blocks[self.company.currency_id.name])
        self.assertColumns(blocks['EUR'], untaxed=100, amount=100, credit_note=100)
        moved = next(line for line in lines if 'Aplicado en otra moneda' in line['name'])
        self.assertColumns(moved, credit_note=-2000)

    def test_totals_add_every_supplier(self):
        other = self.env['res.partner'].create({'name': 'Other supplier', 'phone': '5557654321'})
        self._payment(30, '2026-11-08', self._bill(100, '2026-11-05'))
        self._bill(40, '2026-11-09', partner=other)
        self._entry(self.company_data['default_journal_misc'], '2026-11-10', -5, self.expense)
        lines = self._lines(partners=self.supplier | other)
        self.assertColumns(self._total(lines), untaxed=140, amount=145, paid=30, balance=115)


@tagged('post_install', '-at_install')
class TestVendorPaymentReport(VendorStatementCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.report = cls.env.ref('entintados_pdv.vendor_payment_detail_report')

    def assertColumns(self, line, paid=0, advance=0, balance=0, in_process=0):
        self.assertTrue(line)
        values = self._values(line)
        self.assertEqual(
            [values[column] or 0 for column in ('paid', 'advance', 'balance', 'in_process')],
            [paid, advance, balance, in_process],
        )

    def _total(self, lines, currency=None):
        name = f'Total {(currency or self.company.currency_id).name}'
        return next((line for line in lines if line['name'] == name), None)

    def _sections(self, lines):
        return [line['name'] for line in lines if line.get('class') == 'o_vendor_documents_section']

    def test_only_payments_are_listed(self):
        first, second = self._bill(500, '2026-09-10'), self._bill(1000, '2026-11-05')
        payment = self._payment(1500, '2026-11-20', first | second)
        self._bill(300, '2026-11-12', 'in_refund')
        self._entry(self.company_data['default_journal_misc'], '2026-11-10', 60, self.expense)
        lines = self._lines()
        self.assertEqual(self._sections(lines), ['Pagos y anticipos'])
        self.assertColumns(self._document(lines, payment), paid=1500)
        self.assertEqual(self._applied(lines, payment, first)['paid'], 500)
        self.assertEqual(self._applied(lines, payment, second)['paid'], 1000)
        self.assertColumns(self._blocks(lines)[0], paid=1500)
        self.assertColumns(self._total(lines), paid=1500)
        # Una columna sin movimientos muestra cero, no un espacio vacío.
        self.assertEqual(self._values(self._blocks(lines)[0])['advance'], 0)
        self.assertEqual(len(lines), len({line['id'] for line in lines}))

    def test_amounts_do_not_repeat_the_currency(self):
        self._payment(1500, '2026-11-20')
        options = self._options()
        line = self._blocks(self.report._format_lines_for_display(self.report._get_lines(options), options))[0]
        self.assertIn(self.company.currency_id.name, line['name'])
        paid = next(column for column in line['columns'] if column['expression_label'] == 'paid')
        self.assertEqual(paid['name'], '1,500.00')

    def test_supplier_without_payments_is_not_listed(self):
        self._bill(1000, '2026-11-05')
        self.assertFalse(self._lines())

    def test_available_amount_is_positive(self):
        advance = self._payment(2000, '2026-10-03', is_supplier_prepayment=True)
        bill = self._bill(500, '2026-11-05')
        self._reconcile(advance.move_id, bill)
        payment = self._payment(100, '2026-11-08')
        lines = self._lines()
        self.assertColumns(self._document(lines, advance), advance=2000, balance=1500)
        self.assertColumns(self._document(lines, payment), paid=100, balance=100)
        self.assertColumns(self._blocks(lines)[0], paid=100, advance=2000, balance=1600)

    def test_refund_reduces_payments(self):
        self._payment(1000, '2026-11-10', self._bill(1000, '2026-11-05'))
        refund = self._payment(
            250, '2026-11-20', self._bill(250, '2026-11-15', 'in_refund'),
            method=self.bank.inbound_payment_method_line_ids[:1], payment_type='inbound',
        )
        lines = self._lines()
        self.assertColumns(self._document(lines, refund), paid=-250)
        self.assertColumns(self._blocks(lines)[0], paid=750)

    def test_unposted_payment_only_counts_in_process(self):
        bill = self._bill(1000, '2026-11-05')
        payment = self._payment(1200, '2026-11-10', bill, method=self.unposted_method)
        lines = self._lines()
        self.assertEqual(self._sections(lines), ['Pagos sin asiento contable'])
        self.assertColumns(self._document(lines, payment), in_process=1200)
        self.assertEqual(self._applied(lines, payment, bill)['in_process'], 1000)
        self.assertColumns(self._blocks(lines)[0], in_process=1200)
        self.assertColumns(self._total(lines), in_process=1200)

    def test_payment_in_other_currency(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        name = self.company.currency_id.name
        payment = self._payment(2000, '2026-11-10', self._bill(100, '2026-11-05', currency=euro))
        lines = self._lines()
        self.assertEqual([line['name'] for line in self._blocks(lines)], ['Statement supplier · EUR'])
        self.assertColumns(self._document(lines, payment), paid=100)
        self.assertIn(f'Pagado con {name} 2,000.00', self._document_values(lines, payment)['ref'])
        self.assertColumns(self._total(lines, euro), paid=100)

    def test_earlier_payment_applied_in_other_currency(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        for column, values in (('paid', {}), ('advance', {'is_supplier_prepayment': True})):
            with self.subTest(column=column), self.cr.savepoint() as savepoint:
                payment = self._payment(2000, '2026-10-20', **values)
                self._reconcile(payment.move_id, self._bill(100, '2026-11-05', currency=euro))
                lines = self._lines()
                self.assertEqual(self._sections(lines), ['Pagos y anticipos'] * 2)
                blocks = {line['name'].rsplit(' ', 1)[1]: line for line in self._blocks(lines)}
                self.assertColumns(blocks[self.company.currency_id.name])
                self.assertColumns(blocks['EUR'], **{column: 100})
                moved = next(line for line in lines if 'Aplicado en otra moneda' in line['name'])
                self.assertColumns(moved, **{column: -2000})
                savepoint.rollback()
                self.env.invalidate_all()

    def test_totals_add_every_supplier(self):
        other = self.env['res.partner'].create({'name': 'Other supplier', 'phone': '5557654321'})
        self._payment(100, '2026-11-08')
        self._payment(40, '2026-11-09', partner_id=other.id, is_supplier_prepayment=True)
        self._payment(7, '2026-11-09', partner_id=other.id, method=self.unposted_method)
        lines = self._lines(partners=self.supplier | other)
        self.assertColumns(self._blocks(lines, 'Other supplier')[0], advance=40, balance=40, in_process=7)
        self.assertColumns(self._total(lines), paid=100, advance=40, balance=140, in_process=7)

    def test_invoiced_advance_is_informative(self):
        account = self.env['account.account'].create({
            'name': 'Payment supplier advances', 'code': 'VPTADV', 'account_type': 'asset_current',
            'reconcile': True, 'company_ids': [Command.set(self.company.ids)],
        })
        self.company.supplier_advance_account_id = account
        advance = self._create_invoice(
            move_type='in_invoice', partner_id=self.supplier, invoice_date='2026-11-05', date='2026-11-05', post=True,
            currency_id=self.company.currency_id,
            invoice_line_ids=[Command.create({
                'name': 'Advance', 'price_unit': 1000, 'account_id': account.id,
                'tax_ids': [Command.set(self.tax_purchase_a.ids)],
            })],
        )
        label = 'Anticipos facturados por aplicar (informativo, sin impuestos)'
        lines = self._lines()
        self.assertFalse(self._blocks(lines))
        self.assertColumns(self._total(lines))
        self.assertEqual(self._summary(lines, label), 1000)
        self._payment(advance.amount_total, '2026-11-06', advance)
        lines = self._lines()
        self.assertColumns(self._total(lines), paid=advance.amount_total)
        self.assertEqual(self._summary(lines, label), 1000)

    def test_expands_one_by_one(self):
        euro = self.setup_other_currency('EUR', rates=[('2026-01-01', 0.05)])
        early = self._payment(3000, '2026-10-20')
        self._reconcile(early.move_id, self._bill(100, '2026-11-05', currency=euro))
        self._payment(50, '2026-11-09', method=self.unposted_method)
        lines = self._lines()
        options = self._options(unfold_all=False)
        blocks = self._blocks(self.report._get_lines(options))
        self.assertEqual(len(blocks), 2)
        for block in blocks:
            expanded = self.report.get_expanded_lines(
                options, block['id'], None, block['expand_function'], None, 0, None)
            self.assertEqual(
                [line['id'] for line in expanded],
                [line['id'] for line in lines if line['id'].startswith(block['id'] + '|')],
            )

    def test_menu_and_access(self):
        menus = self.env.ref('entintados_pdv.menu_vendor_payment_detail_report')
        self._payment(100, '2026-11-08')
        self._payment(50, '2026-11-09', method=self.unposted_method)
        for name in ('invoice', 'basic', 'readonly', 'manager'):
            user = self.env['res.users'].create({
                'name': name, 'login': f'payment_report_{name}', 'company_id': self.company.id,
                'company_ids': [Command.set(self.company.ids)],
                'group_ids': [Command.set([self.env.ref(f'account.group_account_{name}').id])],
            })
            self.env.invalidate_all()
            with self.subTest(group=name):
                visible = menus.id in self.env['ir.ui.menu'].with_user(user)._visible_menu_ids()
                self.assertEqual(visible, name != 'invoice')
                if visible:
                    report = self.report.with_user(user).with_company(self.company)
                    lines = report._get_lines(report.get_options(self._options()))
                    self.assertColumns(self._total(lines), paid=100, balance=100, in_process=50)

    @freeze_time('2026-12-28')
    def test_default_period_and_filters(self):
        options = self.report.get_options({'selected_variant_id': self.report.id})
        self.assertEqual((options['date']['date_from'], options['date']['date_to']), ('2026-12-01', '2026-12-28'))
        category = self.env['res.partner.category'].create({'name': 'Payment category'})
        self._payment(100, '2026-11-08')
        everyone = self.env['res.partner']
        self.assertFalse(self._blocks(self._lines(partners=everyone, partner_categories=category.ids)))
        self.supplier.category_id = category
        self.assertTrue(self._blocks(self._lines(partners=everyone, partner_categories=category.ids)))
