from collections import defaultdict

from odoo import _, fields, models
from odoo.fields import Domain
from odoo.tools import SQL, format_date


# Orden en que se presentan los movimientos de la cuenta por pagar.
MOVEMENTS = ('bill', 'credit_note', 'payment', 'advance', 'other')
# Columna en la que se muestra el importe de cada tipo de movimiento.
AMOUNT_COLUMNS = {
    'bill': 'amount', 'credit_note': 'credit_note', 'payment': 'paid', 'advance': 'advance',
    'other': 'amount', 'transfer': 'amount',
}


HANDLER = 'account.vendor.statement.report.handler'


class VendorStatementReport(models.Model):
    _inherit = 'account.report'

    def _init_options_date(self, options, previous_options):
        if self.custom_handler_model_name == HANDLER and not previous_options.get('date'):
            # Mes en curso hasta hoy. Se fija aquí para que el encabezado de las columnas use las mismas fechas.
            today = fields.Date.context_today(self)
            previous_options = {**previous_options, 'date': {
                'date_from': fields.Date.to_string(today.replace(day=1)), 'date_to': fields.Date.to_string(today),
                'mode': 'range', 'filter': 'custom',
            }}
        return super()._init_options_date(options, previous_options)


class VendorStatementReportHandler(models.AbstractModel):
    _name = HANDLER
    _inherit = 'account.report.custom.handler'
    _description = 'Estado de cuenta de proveedores'

    def _custom_options_initializer(self, report, options, previous_options):
        super()._custom_options_initializer(report, options, previous_options)
        options['ignore_totals_below_sections'] = True
        options['custom_display_config']['css_custom_class'] = 'vendor_documents_report'

    def _caret_options_initializer(self):
        # La opción estándar de pagos parte de un apunte contable; aquí el renglón ya es el pago.
        return {
            **super()._caret_options_initializer(),
            'account.payment': [{'name': _('Ver pago'), 'action': 'caret_option_open_record_form'}],
        }

    # Todos los importes llevan el signo de la deuda: positivo aumenta lo que se debe al proveedor.

    def _statement_scope(self, options):
        """Compañías, fechas y contactos comerciales (None: todos) que abarca el reporte."""
        dates = options['date']
        partners = None
        if options.get('partner_ids'):
            selected = self.env['res.partner'].browse(int(partner) for partner in options['partner_ids'])
            partners = selected.commercial_partner_id.ids
        if options.get('partner_categories'):
            categories = [int(category) for category in options['partner_categories']]
            tagged = self.env['res.partner'].with_context(active_test=False).search([('category_id', 'in', categories)])
            tagged = tagged.filtered(lambda partner: partner == partner.commercial_partner_id)
            partners = tagged.ids if partners is None else [partner for partner in partners if partner in tagged.ids]
        return {
            'companies': self._statement_companies(options).ids,
            'date_from': fields.Date.to_date(dates['date_from']),
            'date_to': fields.Date.to_date(dates['date_to']),
            'partners': partners,
        }

    def _statement_companies(self, options):
        """Las opciones llegan del navegador: solo valen las compañías activas del usuario."""
        requested = self.env['account.report'].get_report_company_ids(options)
        return self.env.companies.filtered(lambda company: company.id in requested)

    def _statement_readable_lines(self, scope):
        """Apuntes por pagar publicados hasta el corte, con los permisos y reglas de acceso del usuario."""
        return self.env['account.move.line']._search([
            ('account_id.account_type', '=', 'liability_payable'), ('parent_state', '=', 'posted'),
            ('company_id', 'in', scope['companies']), ('date', '<=', scope['date_to']),
        ]).subselect()

    def _statement_source(self, prefix):
        """Tablas de un apunte, con alias propios para poder unir los dos lados de una conciliación."""
        names = {name: SQL.identifier(prefix + name) for name in ('line', 'move', 'journal', 'account', 'partner', 'payment')}
        return SQL(
            """account_move_line %(line)s
            JOIN account_move %(move)s ON %(move)s.id = %(line)s.move_id
            JOIN account_journal %(journal)s ON %(journal)s.id = %(move)s.journal_id
            JOIN account_account %(account)s ON %(account)s.id = %(line)s.account_id
            LEFT JOIN res_partner %(partner)s ON %(partner)s.id = %(line)s.partner_id
            LEFT JOIN account_payment %(payment)s ON %(payment)s.id = %(move)s.origin_payment_id""",
            **names,
        )

    def _statement_line_columns(self, prefix):
        names = {name: SQL.identifier(prefix + name) for name in ('line', 'move', 'journal', 'partner', 'payment')}
        aliases = {f'as_{name}': SQL.identifier(prefix + name)
                   for name in ('id', 'move_id', 'date', 'currency_id', 'company_id', 'partner_id', 'kind')}
        return SQL(
            """%(line)s.id AS %(as_id)s, %(line)s.move_id AS %(as_move_id)s, %(line)s.date AS %(as_date)s,
            %(line)s.currency_id AS %(as_currency_id)s, %(line)s.company_id AS %(as_company_id)s,
            %(partner)s.commercial_partner_id AS %(as_partner_id)s,
            CASE
                WHEN %(move)s.move_type IN ('in_invoice', 'in_receipt') THEN 'bill'
                WHEN %(move)s.move_type = 'in_refund' THEN 'credit_note'
                WHEN %(payment)s.is_supplier_prepayment THEN 'advance'
                WHEN %(payment)s.id IS NOT NULL OR %(move)s.statement_line_id IS NOT NULL
                     OR %(journal)s.type IN ('bank', 'cash', 'credit') THEN 'payment'
                ELSE 'other'
            END AS %(as_kind)s""",
            **names, **aliases,
        )

    def _statement_conditions(self, scope):
        conditions = [SQL("line.id IN %s", self._statement_readable_lines(scope))]
        if scope['partners'] is not None:
            conditions.append(SQL("partner.commercial_partner_id = ANY(%s)", list(scope['partners'])))
        return SQL(" AND ").join(conditions)

    def _statement_rows(self, query):
        self.env.flush_all()
        self.env.cr.execute(query)
        return self.env.cr.dictfetchall()

    def _statement_applied(self, line, condition):
        """Importe ya aplicado al apunte, con el signo que reduce su deuda o su saldo a favor.

        Un pago regresado a borrador conserva sus conciliaciones: solo cuentan las que tienen ambos lados publicados.
        """
        return SQL(
            """(COALESCE((SELECT SUM(partial.debit_amount_currency) FROM account_partial_reconcile partial
                             JOIN account_move_line other ON other.id = partial.credit_move_id
                            WHERE partial.debit_move_id = %(line)s.id AND other.parent_state = 'posted'
                              AND %(condition)s), 0)
              - COALESCE((SELECT SUM(partial.credit_amount_currency) FROM account_partial_reconcile partial
                             JOIN account_move_line other ON other.id = partial.debit_move_id
                            WHERE partial.credit_move_id = %(line)s.id AND other.parent_state = 'posted'
                              AND %(condition)s), 0))""",
            line=SQL.identifier(line), condition=condition,
        )

    def _statement_partials(self, condition):
        """Conciliaciones con los datos de sus dos apuntes, ambos publicados."""
        return self._statement_rows(SQL(
            """SELECT partial.id, partial.max_date, partial.amount, partial.exchange_move_id,
                      partial.debit_amount_currency, partial.credit_amount_currency,
                      %s, %s
                 FROM account_partial_reconcile partial
                 JOIN (%s) ON debit_line.id = partial.debit_move_id
                 JOIN (%s) ON credit_line.id = partial.credit_move_id
                WHERE debit_line.parent_state = 'posted' AND credit_line.parent_state = 'posted' AND (%s)
             ORDER BY partial.max_date, partial.id""",
            self._statement_line_columns('debit_'), self._statement_line_columns('credit_'),
            self._statement_source('debit_'), self._statement_source('credit_'), condition,
        ))

    def _statement_transfer_sides(self, partial):
        """Lado que cambia de moneda y lado que la fija, en una conciliación entre monedas."""
        for kind in ('bill', 'credit_note'):
            if partial['credit_kind'] == kind:
                break
            if partial['debit_kind'] == kind:
                return 'credit', 'debit'
        return 'debit', 'credit'

    def _statement_transfers(self, scope):
        """Aplicaciones entre monedas: el apunte `source` pasa a la moneda del documento que salda."""
        partner_condition = SQL()
        if scope['partners'] is not None:
            partner_condition = SQL(
                "AND (debit_partner.commercial_partner_id = ANY(%(partners)s) "
                "OR credit_partner.commercial_partner_id = ANY(%(partners)s))",
                partners=list(scope['partners']),
            )
        transfers = []
        for partial in self._statement_partials(SQL(
            """debit_line.currency_id != credit_line.currency_id
               AND debit_line.id IN %(lines)s AND credit_line.id IN %(lines)s
               AND partial.max_date <= %(date_to)s %(partners)s""",
            lines=self._statement_readable_lines(scope), date_to=scope['date_to'], partners=partner_condition,
        )):
            source, target = self._statement_transfer_sides(partial)
            if scope['partners'] is not None and partial[f'{source}_partner_id'] not in scope['partners']:
                continue
            sign = 1 if source == 'debit' else -1
            transfers.append({
                'partial_id': partial['id'], 'line_id': partial[f'{source}_id'], 'move_id': partial[f'{source}_move_id'],
                'partner_id': partial[f'{source}_partner_id'], 'kind': partial[f'{source}_kind'],
                'date': partial[f'{source}_date'], 'transfer_date': partial['max_date'],
                'source_currency_id': partial[f'{source}_currency_id'],
                'target_currency_id': partial[f'{target}_currency_id'],
                'target_line_id': partial[f'{target}_id'],
                'target_move_id': partial[f'{target}_move_id'], 'target_kind': partial[f'{target}_kind'],
                'source_amount': sign * partial[f'{source}_amount_currency'],
                'target_amount': -sign * partial[f'{target}_amount_currency'],
                'company_amount': sign * partial['amount'],
                'exchange_move_id': partial['exchange_move_id'],
                'exchange_partial_id': None, 'exchange_line_id': None, 'exchange_amount': 0.0,
            })
        self._merge_exchange_differences(transfers, scope)
        return transfers

    def _merge_exchange_differences(self, transfers, scope):
        """Suma a cada aplicación la diferencia cambiaria que completa el importe pagado en su moneda."""
        exchange_moves = [item['exchange_move_id'] for item in transfers if item['exchange_move_id']]
        if not exchange_moves:
            return
        partials = {}
        for partial in self._statement_partials(SQL(
            "debit_line.move_id = ANY(%(moves)s) OR credit_line.move_id = ANY(%(moves)s)", moves=exchange_moves,
        )):
            for side, other, sign in (('debit', 'credit', 1), ('credit', 'debit', -1)):
                partials[partial[f'{side}_id'], partial[f'{other}_move_id']] = (partial, side, other, sign)
        for transfer in transfers:
            partial, side, other, sign = partials.get(
                (transfer['line_id'], transfer['exchange_move_id']), (None, None, None, 0))
            if not partial or partial[f'{other}_currency_id'] != transfer['source_currency_id']:
                continue
            # La diferencia se registra al cierre del mes: si cae en otro período se deja como ajuste.
            date = partial[f'{other}_date']
            if date > scope['date_to'] or (date >= scope['date_from']) != (transfer['transfer_date'] >= scope['date_from']):
                continue
            amount = sign * partial[f'{side}_amount_currency']
            transfer.update({
                'exchange_partial_id': partial['id'], 'exchange_line_id': partial[f'{other}_id'],
                'exchange_amount': amount, 'source_amount': transfer['source_amount'] + amount,
            })

    def _vendor_statements(self, options):
        """Un bloque por contacto comercial y moneda; la suma de sus movimientos es el saldo final."""
        scope = self._statement_scope(options)
        date_from = scope['date_from']
        keys = ('opening', *MOVEMENTS, 'company_closing', 'in_process', 'advance_available')
        blocks = defaultdict(lambda: dict.fromkeys(keys, 0.0))
        for row in self._statement_rows(SQL(
            """SELECT partner_id, currency_id, kind, date >= %s AS in_period,
                      -SUM(amount_currency) AS amount, -SUM(balance) AS company_amount
                 FROM (SELECT %s, line.amount_currency, line.balance FROM %s WHERE %s) entries
             GROUP BY 1, 2, 3, 4""",
            date_from, self._statement_line_columns(''), self._statement_source(''), self._statement_conditions(scope),
        )):
            block = blocks[row['partner_id'], row['currency_id']]
            block[row['kind'] if row['in_period'] else 'opening'] += row['amount']
            block['company_closing'] += row['company_amount']
        for transfer in self._statement_transfers(scope):
            source = blocks[transfer['partner_id'], transfer['source_currency_id']]
            target = blocks[transfer['partner_id'], transfer['target_currency_id']]
            in_period = transfer['transfer_date'] >= date_from
            target[transfer['kind'] if in_period else 'opening'] += transfer['target_amount']
            if not in_period:
                source_key = 'opening'
            else:
                source_key = transfer['kind'] if transfer['date'] >= date_from else 'other'
            source[source_key] += transfer['source_amount']
            source['other' if in_period else 'opening'] -= transfer['exchange_amount']
            source['company_closing'] += transfer['company_amount']
            target['company_closing'] -= transfer['company_amount']

        pending = self._statement_pending_payments(scope)
        for key, items in pending.items():
            blocks[key]['in_process'] = sum(item['amount'] for item in items)
        for key, amount in self._statement_invoiced_advances(scope).items():
            blocks[key]['advance_available'] = amount

        statements = []
        company_currency = self.env.company.currency_id
        for (partner_id, currency_id), values in blocks.items():
            currency = self.env['res.currency'].browse(currency_id)
            values.update({key: (company_currency if key == 'company_closing' else currency).round(value)
                           for key, value in values.items()})
        # Los importes de un bloque pueden compensarse y dejarlo en cero aunque tenga documentos por mostrar.
        empty = [key for key, values in blocks.items() if not any(values.values()) and not pending.get(key)]
        documents = self._vendor_statement_documents(options, {key[0] for key in empty}) if empty else {}
        for key in empty:
            if not documents.get(key):
                del blocks[key]
        partners = self.env['res.partner'].browse({partner_id for partner_id, _currency in blocks if partner_id})
        for (partner_id, currency_id), values in blocks.items():
            currency = self.env['res.currency'].browse(currency_id)
            statements.append({
                **values,
                'partner': self.env['res.partner'].browse(partner_id or []).with_prefetch(partners.ids),
                'currency': currency,
                'pending': pending.get((partner_id, currency_id), []),
                'closing': currency.round(values['opening'] + sum(values[key] for key in MOVEMENTS)),
            })
        return sorted(statements, key=lambda item: (
            not item['partner'], item['partner'].display_name or '', item['partner'].id or 0, item['currency'].name,
        ))

    def _statement_invoiced_advances(self, scope):
        """Saldo al corte de la cuenta de anticipos a proveedores. Es un activo: no forma parte de lo que se debe."""
        accounts = Domain.OR(
            Domain('company_id', '=', company.id) & Domain('account_id', '=', company.supplier_advance_account_id.id)
            for company in self.env['res.company'].browse(scope['companies']) if company.supplier_advance_account_id
        )
        domain = accounts & Domain([('parent_state', '=', 'posted'), ('date', '<=', scope['date_to'])])
        if scope['partners'] is not None:
            domain &= Domain('partner_id.commercial_partner_id', 'in', scope['partners'])
        result = defaultdict(float)
        for partner, currency, amount in self.env['account.move.line']._read_group(
            domain, ['partner_id', 'currency_id'], ['amount_currency:sum'],
        ):
            result[partner.commercial_partner_id.id or None, currency.id] += amount
        return result

    def _statement_open_documents(self, scope, move_ids):
        """Saldo y vencimiento al corte de facturas y notas de crédito: {id: {'balance', 'due'}}."""
        if not move_ids:
            return {}
        rows = self._statement_rows(SQL(
            """SELECT line.move_id, COALESCE(line.date_maturity, line.date) AS due,
                      - line.amount_currency + %(applied)s AS balance
                 FROM account_move_line line
                WHERE line.move_id = ANY(%(moves)s) AND line.id IN %(lines)s
             ORDER BY due""",
            applied=self._statement_applied('line', SQL("partial.max_date <= %s", scope['date_to'])),
            moves=list(move_ids), lines=self._statement_readable_lines(scope),
        ))
        documents = {}
        for row in rows:
            currency = self.env['account.move'].browse(row['move_id']).with_prefetch(move_ids).currency_id
            document = documents.setdefault(row['move_id'], {'balance': 0.0, 'due': None})
            document['balance'] = currency.round(document['balance'] + row['balance'])
            if not document['due'] and not currency.is_zero(row['balance']):
                document['due'] = row['due']
        return documents

    def _statement_pending_payments(self, scope):
        """Pagos sin asiento, en proceso o validados, repartidos entre sus facturas, por (contacto comercial, moneda).

        No forman parte del saldo: solo indican qué quedaría por pagar cuando se contabilicen.
        """
        domain = [
            ('partner_type', '=', 'supplier'), ('state', 'in', ('in_process', 'paid')), ('move_id', '=', False),
            ('company_id', 'in', scope['companies']), ('date', '<=', scope['date_to']),
        ]
        if scope['partners'] is not None:
            domain.append(('partner_id.commercial_partner_id', 'in', scope['partners']))
        payments = self.env['account.payment'].search(domain, order='date, id')
        documents = self._statement_open_documents(scope, payments.invoice_ids.ids)
        settled = {move_id for move_id, document in documents.items() if not document['balance']}
        result = defaultdict(list)
        for payment in payments:
            # Un pago validado cuyas facturas ya se saldaron, por ejemplo desde el banco, no deja nada por contabilizar.
            if payment.state == 'paid' and payment.invoice_ids and settled.issuperset(payment.invoice_ids.ids):
                continue
            partner_id = payment.partner_id.commercial_partner_id.id or None
            sign = 1 if payment.payment_type == 'outbound' else -1
            captured = {}
            # Los pagos agrupados se leen con permisos elevados: solo lectura no tiene acceso a ellos.
            for line in payment.sudo().monthly_vendor_group_ids.line_ids.filtered('selected'):
                if line.amount_to_pay:
                    captured[line.invoice_id.id] = line.currency_id._convert(
                        line.amount_to_pay, line.invoice_id.currency_id, payment.company_id, payment.date)
            remaining = payment.amount
            entries = {}
            linked = payment.invoice_ids.filtered(lambda move: sign * documents.get(move.id, {}).get('balance', 0) > 0)
            for move in linked.sorted(lambda move: (documents[move.id]['due'], move.id)):
                currency = move.currency_id
                target = min(sign * documents[move.id]['balance'], captured.get(move.id, float('inf')))
                cost = currency._convert(target, payment.currency_id, payment.company_id, payment.date)
                if payment.currency_id.compare_amounts(cost, remaining) > 0:
                    cost = remaining
                    target = payment.currency_id._convert(cost, currency, payment.company_id, payment.date)
                if payment.currency_id.is_zero(cost) or currency.is_zero(target):
                    continue
                remaining = payment.currency_id.round(remaining - cost)
                documents[move.id]['balance'] = currency.round(documents[move.id]['balance'] - sign * target)
                entry = entries.setdefault(currency, {'amount': 0.0, 'original': 0.0, 'applications': []})
                entry['amount'] += sign * target
                entry['original'] += cost
                entry['applications'].append({'move_id': move.id, 'move': move, 'amount': sign * target})
            if not payment.currency_id.is_zero(remaining):
                entry = entries.setdefault(payment.currency_id, {'amount': 0.0, 'original': 0.0, 'applications': []})
                entry['amount'] += sign * remaining
                entry['unapplied'] = sign * remaining
            for currency, entry in entries.items():
                result[partner_id, currency.id].append({
                    **entry, 'payment': payment,
                    'original': (payment.currency_id.id, entry['original']) if currency != payment.currency_id else None,
                })
        return result

    def _statement_counterparts(self, scope, partner_ids):
        """Importes conciliados al corte con otro contacto o con una compañía que no está activa.

        La conciliación salda el documento, pero la deuda sigue en su contacto y compañía: este importe es la diferencia.
        """
        companies = scope['companies']
        result = defaultdict(dict)
        for partial in self._statement_partials(SQL(
            """partial.max_date <= %(date_to)s
               AND (debit_line.id IN %(lines)s OR credit_line.id IN %(lines)s)
               AND (COALESCE(debit_partner.commercial_partner_id, 0) = ANY(%(partners)s)
                    OR COALESCE(credit_partner.commercial_partner_id, 0) = ANY(%(partners)s))
               AND (debit_partner.commercial_partner_id IS DISTINCT FROM credit_partner.commercial_partner_id
                    OR debit_line.company_id != ALL(%(companies)s) OR credit_line.company_id != ALL(%(companies)s))""",
            date_to=scope['date_to'], lines=self._statement_readable_lines(scope),
            partners=[partner or 0 for partner in partner_ids], companies=companies,
        )):
            both_active = partial['debit_company_id'] in companies and partial['credit_company_id'] in companies
            transferred = both_active and partial['debit_currency_id'] != partial['credit_currency_id']
            for side, other, sign in (('debit', 'credit', 1), ('credit', 'debit', -1)):
                partner_id = partial[f'{side}_partner_id']
                if partial[f'{side}_company_id'] not in companies or partner_id not in partner_ids:
                    continue
                # Entre monedas, el importe queda en la del documento saldado.
                money = self._statement_transfer_sides(partial)[1] if transferred else side
                amount = -sign * partial[f'{money}_amount_currency']
                if not amount:
                    continue
                company_id = None if both_active else partial[f'{other}_company_id']
                counterpart = result[partner_id, partial[f'{money}_currency_id']].setdefault(
                    (company_id, None if company_id else partial[f'{other}_partner_id']), {'amount': 0.0, 'move_ids': []})
                counterpart['amount'] += amount
                counterpart['move_ids'].append(partial[f'{side}_move_id'])
        return result

    def _vendor_statement_documents(self, options, partner_ids):
        """Documentos del período o con importe abierto a su inicio, por (contacto comercial, moneda)."""
        scope = {**self._statement_scope(options), 'partners': None}
        date_from, date_to = scope['date_from'], scope['date_to']
        partners = SQL("COALESCE(partner.commercial_partner_id, 0) = ANY(%s)", [partner or 0 for partner in partner_ids])
        lines = self._statement_rows(SQL(
            """WITH entries AS (
                   SELECT %(columns)s, line.amount_currency, line.date_maturity
                     FROM %(source)s WHERE %(conditions)s AND %(partners)s
               ), relevant AS (
                   SELECT entries.move_id
                     FROM entries
                     JOIN res_currency currency ON currency.id = entries.currency_id
                    WHERE entries.date >= %(date_from)s
                       OR ROUND(entries.amount_currency - %(applied)s, currency.decimal_places) != 0
               )
               SELECT * FROM entries WHERE move_id IN (SELECT move_id FROM relevant) ORDER BY date, move_id, id""",
            columns=self._statement_line_columns(''), source=self._statement_source(''),
            conditions=self._statement_conditions(scope), partners=partners, date_from=date_from,
            applied=self._statement_applied('entries', SQL("partial.max_date < %s", date_from)),
        ))
        documents = {}
        lines_by_id = {}
        for line in lines:
            document = documents.setdefault((line['partner_id'], line['currency_id'], line['move_id']), {
                'move_id': line['move_id'], 'kind': line['kind'], 'date': line['date'],
                'amount': 0.0, 'balance': 0.0, 'applications': [], 'installments': [], 'original': None,
            })
            installment = {'due': line['date_maturity'] or line['date'], 'balance': -line['amount_currency']}
            document['amount'] -= line['amount_currency']
            document['installments'].append(installment)
            lines_by_id[line['id']] = (document, installment)

        partials = self._statement_partials(SQL(
            """partial.max_date <= %(date_to)s
               AND (partial.debit_move_id = ANY(%(lines)s) OR partial.credit_move_id = ANY(%(lines)s))""",
            date_to=date_to, lines=list(lines_by_id),
        )) if lines_by_id else []
        for partial in partials:
            for side, other, sign in (('debit', 'credit', 1), ('credit', 'debit', -1)):
                if partial[f'{side}_id'] not in lines_by_id or not partial[f'{side}_amount_currency']:
                    continue
                document, installment = lines_by_id[partial[f'{side}_id']]
                amount = sign * partial[f'{side}_amount_currency']
                installment['balance'] += amount
                same_currency = partial['debit_currency_id'] == partial['credit_currency_id']
                document['applications'].append({
                    'partial_id': partial['id'], 'move_id': partial[f'{other}_move_id'], 'kind': partial[f'{other}_kind'],
                    'date': partial[f'{other}_date'], 'amount': amount,
                    'inactive_company': partial[f'{other}_company_id'] not in scope['companies'],
                    'original': None if same_currency else (
                        partial[f'{other}_currency_id'], partial[f'{other}_amount_currency']),
                })

        # Lo aplicado en otra moneda se muestra en el bloque del documento que saldó.
        moved = defaultdict(dict)
        for transfer in self._statement_transfers(scope):
            if transfer['target_line_id'] in lines_by_id:
                document, _installment = lines_by_id[transfer['target_line_id']]
                for item in document['applications']:
                    if item['partial_id'] == transfer['partial_id']:
                        item['original'] = (transfer['source_currency_id'], abs(transfer['source_amount']))
            if transfer['line_id'] not in lines_by_id:
                continue
            document, _installment = lines_by_id[transfer['line_id']]
            in_period = transfer['transfer_date'] >= date_from
            same_period = transfer['date'] >= date_from
            exchange_partial_id = transfer['exchange_partial_id']
            if transfer['exchange_line_id'] in lines_by_id:
                exchange, _installment = lines_by_id[transfer['exchange_line_id']]
                exchange['amount'] -= transfer['exchange_amount']
                exchange['applications'] = [
                    item for item in exchange['applications'] if item['partial_id'] != exchange_partial_id
                ]
            hidden = {exchange_partial_id}
            if same_period or not in_period:
                document['amount'] += transfer['source_amount']
                hidden.add(transfer['partial_id'])
            document['applications'] = [
                item for item in document['applications'] if item['partial_id'] not in hidden
            ]
            for item in document['applications']:
                if item['partial_id'] == transfer['partial_id']:
                    item['amount'] = transfer['source_amount']
            if not in_period:
                continue
            key = (transfer['partner_id'], transfer['target_currency_id'], transfer['move_id'])
            target = moved[key]
            if not target:
                target.update({
                    'move_id': transfer['move_id'], 'kind': transfer['kind'], 'date': transfer['date'],
                    'amount': 0.0, 'balance': 0.0, 'applications': [], 'installments': [],
                    'original': [transfer['source_currency_id'], 0.0],
                })
            target['amount'] += transfer['target_amount']
            target['original'][1] += abs(transfer['source_amount'])
            target['applications'].append({
                'partial_id': transfer['partial_id'], 'move_id': transfer['target_move_id'], 'kind': transfer['target_kind'],
                'date': transfer['transfer_date'], 'amount': -transfer['target_amount'], 'original': None,
            })
            if not same_period:
                moved[transfer['partner_id'], transfer['source_currency_id'], transfer['partial_id'], 'transfer'] = {
                    'move_id': transfer['move_id'], 'kind': 'transfer', 'date': transfer['transfer_date'],
                    'amount': transfer['source_amount'], 'balance': 0.0, 'installments': [], 'original': None,
                    'applications': [{
                        'partial_id': transfer['partial_id'], 'move_id': transfer['target_move_id'],
                        'kind': transfer['target_kind'], 'date': transfer['transfer_date'],
                        'amount': -transfer['source_amount'],
                        'original': (transfer['target_currency_id'], abs(transfer['target_amount'])),
                    }],
                }

        result = defaultdict(list)
        for key, document in [*documents.items(), *moved.items()]:
            currency = self.env['res.currency'].browse(key[1])
            document['balance'] = currency.round(sum(item['balance'] for item in document['installments']))
            document['amount'] = currency.round(document['amount'])
            if document['amount'] or document['balance'] or document['applications']:
                result[key[0], key[1]].append(document)
        for items in result.values():
            items.sort(key=lambda item: (item['date'], item['move_id']))
        for key, counterparts in self._statement_counterparts(scope, partner_ids).items():
            currency = self.env['res.currency'].browse(key[1])
            for (company_id, partner_id), values in counterparts.items():
                balance = currency.round(values['amount'])
                if balance:
                    result[key].append({
                        'kind': 'counterpart', 'move_id': values['move_ids'][0], 'date': date_to, 'balance': balance,
                        'amount': balance, 'applications': [], 'installments': [], 'original': None,
                        'company_id': company_id, 'partner_id': partner_id, 'move_ids': list(dict.fromkeys(values['move_ids'])),
                    })
        return result

    def _statement_columns(self, report, options, values, currency=False):
        return [
            report._build_column_dict(values.get(column['expression_label']), column, options=options, currency=currency)
            for column in options['columns']
        ]

    def _statement_bill_totals(self, options):
        """Subtotal e impuestos facturados en el período, por contacto comercial y moneda."""
        scope = self._statement_scope(options)
        domain = [
            ('move_type', 'in', ('in_invoice', 'in_receipt')), ('state', '=', 'posted'),
            ('company_id', 'in', scope['companies']),
            ('date', '>=', scope['date_from']), ('date', '<=', scope['date_to']),
        ]
        if scope['partners'] is not None:
            domain.append(('commercial_partner_id', 'in', scope['partners']))
        return {
            (partner.id or None, currency.id): {'untaxed': untaxed, 'tax': tax}
            for partner, currency, untaxed, tax in self.env['account.move']._read_group(
                domain, ['commercial_partner_id', 'currency_id'], ['amount_untaxed:sum', 'amount_tax:sum'],
            )
        }

    def _statement_header_values(self, statement):
        return {
            'untaxed': statement.get('untaxed', 0), 'tax': statement.get('tax', 0), 'amount': statement['bill'],
            'credit_note': -statement['credit_note'], 'paid': -statement['payment'], 'advance': -statement['advance'],
            'balance': statement['closing'], 'in_process': statement['in_process'],
        }

    def _statement_summary(self, options, statement):
        """Renglones del resumen: (clave, nombre, importe con signo, moneda)."""
        currency = statement['currency']
        rows = [
            ('opening', _('Saldo inicial'), statement['opening']),
            ('bill', _('Facturas'), statement['bill']),
            ('credit_note', _('Notas de crédito'), statement['credit_note']),
            ('payment', _('Pagos y anticipos'), currency.round(statement['payment'] + statement['advance'])),
        ]
        if statement['other']:
            rows.append(('other', _('Otros movimientos'), statement['other']))
        rows.append(('closing', _('Saldo final'), statement['closing']))
        rows = [(*row, currency) for row in rows]
        companies = self._statement_companies(options)
        company_currency = self.env.company.currency_id
        if currency != company_currency and companies.currency_id == company_currency:
            rows.append(('company_closing', _('Saldo final en %s', company_currency.name),
                         statement['company_closing'], company_currency))
        if statement['pending']:
            rows.append(('after_pending', _('Por pagar después de pagos en proceso'),
                         currency.round(statement['closing'] - statement['in_process']), currency))
        if statement['advance_available']:
            rows.append(('advance_available', _('Anticipos facturados por aplicar (sin impuestos)'),
                         statement['advance_available'], currency))
        return rows

    def _statement_summary_lines(self, report, options, statement, parent_line_id, level):
        return [{
            'id': report._get_generic_line_id(None, None, parent_line_id=parent_line_id, markup=f'summary_{key}'),
            'parent_id': parent_line_id, 'name': name, 'level': level,
            'class': f'o_vendor_statement_{key}',
            'columns': self._statement_columns(report, options, {'balance': amount}, currency),
        } for key, name, amount, currency in self._statement_summary(options, statement)]

    def _dynamic_lines_generator(self, report, options, all_column_groups_expression_totals, warnings=None):
        lines = []
        totals = {}
        pending = defaultdict(list)
        bill_totals = self._statement_bill_totals(options)
        for statement in self._vendor_statements(options):
            partner, currency = statement['partner'], statement['currency']
            statement.update(bill_totals.get((partner.id or None, currency.id), {}))
            pending[currency] += statement['pending']
            total = totals.setdefault(currency, defaultdict(float))
            for key, value in statement.items():
                if key not in ('partner', 'currency', 'pending'):
                    total[key] += value
            line_id = report._get_generic_line_id(
                'res.partner', partner.id or None, markup=f'vendor_statement_{currency.id}')
            lines.append((0, {
                'id': line_id, 'name': f"{partner.display_name or _('Sin proveedor')} · {currency.name}",
                'level': 2, 'unfoldable': True, 'class': 'o_vendor_documents_supplier',
                'unfolded': line_id in options.get('unfolded_lines', []) or options.get('unfold_all'),
                'expand_function': '_report_expand_unfoldable_line_vendor_statement',
                'columns': self._statement_columns(report, options, self._statement_header_values(statement), currency),
            }))
        for currency, total in totals.items():
            line_id = report._get_generic_line_id('res.currency', currency.id, markup='vendor_statement_total')
            total = {**{key: currency.round(value) for key, value in total.items()},
                     'currency': currency, 'pending': pending[currency]}
            lines.append((0, {
                'id': line_id, 'name': _('Total %s', currency.name), 'level': 1,
                'columns': self._statement_columns(report, options, self._statement_header_values(total), currency),
            }))
            lines += [(0, line) for line in self._statement_summary_lines(report, options, total, line_id, 3)]
        return lines

    def _custom_unfold_all_batch_data_generator(self, report, options, lines_to_expand_by_function):
        if not lines_to_expand_by_function:
            return None
        return self._statement_details(options)

    def _statement_details(self, options):
        statements = self._vendor_statements(options)
        documents = self._vendor_statement_documents(options, [item['partner'].id or None for item in statements])
        entries = [entry for items in documents.values() for item in items for entry in (item, *item['applications'])]
        # Un mismo lote de lectura para todos los asientos: sin él, cada renglón haría sus propias consultas.
        move_ids = defaultdict(set)
        for entry in entries:
            move_ids[bool(entry.get('inactive_company'))].add(entry['move_id'])
        for entry in entries:
            inactive = bool(entry.get('inactive_company'))
            # De una compañía sin activar solo se muestran folio, fecha e importe; por eso se lee con permisos elevados.
            entry['move'] = self.env['account.move'].sudo(inactive).browse(entry['move_id']).with_prefetch(move_ids[inactive])
        return {
            'statements': {(item['partner'].id or None, item['currency'].id): item for item in statements},
            'documents': documents,
        }

    def _report_expand_unfoldable_line_vendor_statement(self, line_dict_id, groupby, options, progress,
                                                        offset, unfold_all_batch_data=None):
        report = self.env['account.report'].browse(options['report_id'])
        markup, _model, partner_id = report._parse_line_id(line_dict_id)[-1]
        key = (partner_id, int(markup.rsplit('_', 1)[1]))
        details = unfold_all_batch_data or self._statement_details(
            {**options, 'partner_ids': [partner_id]} if partner_id else options)
        statement = details['statements'].get(key)
        lines = []
        if statement and not offset:
            lines = [
                self._statement_section_line(report, options, line_dict_id, 'summary', _('Resumen')),
                *self._statement_summary_lines(report, options, statement, line_dict_id, 4),
            ]
            in_process = defaultdict(float)
            for payment in statement['pending']:
                for item in payment['applications']:
                    in_process[item['move_id']] += item['amount']
            for section, name, kinds in (
                ('bill', _('Facturas'), ('bill',)),
                ('credit_note', _('Notas de crédito'), ('credit_note',)),
                ('payment', _('Pagos y anticipos'), ('payment', 'advance')),
                ('other', _('Otros movimientos'), ('other', 'transfer')),
            ):
                documents = [item for item in details['documents'].get(key, []) if item['kind'] in kinds]
                if not documents:
                    continue
                lines.append(self._statement_section_line(report, options, line_dict_id, section, name))
                for document in documents:
                    if document['kind'] in ('bill', 'credit_note'):
                        document['in_process'] = in_process.get(document['move_id'])
                    lines += self._statement_document_lines(report, options, line_dict_id, document, statement['currency'])
            counterparts = [item for item in details['documents'].get(key, []) if item['kind'] == 'counterpart']
            if counterparts:
                lines.append(self._statement_section_line(
                    report, options, line_dict_id, 'counterpart', _('Conciliado con otros contactos o compañías')))
                lines += [self._statement_counterpart_line(report, options, line_dict_id, item, statement['currency'])
                          for item in counterparts]
            if statement['pending']:
                lines.append(self._statement_section_line(
                    report, options, line_dict_id, 'pending', _('Pagos sin asiento contable')))
                for payment in statement['pending']:
                    lines += self._statement_pending_lines(report, options, line_dict_id, payment, statement['currency'])
        return {'lines': lines, 'offset_increment': len(lines), 'has_more': False, 'progress': progress}

    def _statement_section_line(self, report, options, parent_line_id, section, name):
        return {
            'id': report._get_generic_line_id(None, None, parent_line_id=parent_line_id, markup=f'section_{section}'),
            'parent_id': parent_line_id, 'name': name, 'level': 3, 'class': 'o_vendor_documents_section',
            'columns': self._statement_columns(report, options, {}),
        }

    def _statement_counterpart_line(self, report, options, parent_line_id, item, currency):
        if item['company_id']:
            company = self.env['res.company'].sudo().browse(item['company_id'])
            name = _('Conciliado en otra compañía · %s', company.name)
        else:
            partner = self.env['res.partner'].browse(item['partner_id'] or [])
            name = _('Conciliado con otro contacto · %s', partner.display_name or _('Sin proveedor'))
        moves = self.env['account.move'].browse(item['move_ids'])
        reference = ', '.join(moves[:3].mapped('name'))
        if len(moves) > 3:
            reference = _('%(names)s y %(count)s más', names=reference, count=len(moves) - 3)
        return {
            'id': report._get_generic_line_id(
                None, None, parent_line_id=parent_line_id,
                markup=f"counterpart_{item['company_id'] or 0}_{item['partner_id'] or 0}"),
            'parent_id': parent_line_id, 'name': name, 'level': 4,
            'columns': self._statement_columns(
                report, options, {'ref': reference, 'balance': item['balance']}, currency),
        }

    def _statement_document_lines(self, report, options, parent_line_id, document, currency):
        kind = document['kind']
        move = document['move']
        record = move.origin_payment_id or move
        column = AMOUNT_COLUMNS[kind]
        # Facturas y otros movimientos muestran su efecto en la deuda; pagos y notas, el importe que la reduce.
        sign = -1 if column != 'amount' else 1
        values = {
            'date': move.date, 'balance': document['balance'], 'in_process': document.get('in_process'),
            column: sign * document['amount'],
        }
        if kind == 'bill':
            values.update(self._statement_bill_values(options, move, document))
        else:
            values['ref'] = self._statement_reference(move, document)
        line_id = report._get_generic_line_id(
            record._name, record.id, parent_line_id=parent_line_id,
            markup=f"{kind}_{document['applications'][0]['partial_id']}" if kind == 'transfer' else kind)
        name = move.name
        if kind == 'transfer':
            name = _('Aplicado en otra moneda · %s', name)
        lines = [{
            'id': line_id, 'parent_id': parent_line_id, 'name': name, 'level': 4,
            'caret_options': record._name,
            'columns': self._statement_columns(report, options, values, currency),
        }]
        labels = {
            'bill': _('Factura'), 'credit_note': _('Nota de crédito'), 'payment': _('Pago'),
            'advance': _('Anticipo'), 'other': _('Otro movimiento'),
        }
        applied = {}
        for item in document['applications']:
            entry = applied.setdefault((item['move_id'], item['kind']), {**item, 'amount': 0.0, 'originals': []})
            entry['amount'] += item['amount']
            if item['original']:
                entry['originals'].append(item['original'])
        for item in sorted(applied.values(), key=lambda entry: (entry['date'], entry['move_id'])):
            applied_move = item['move']
            applied_record = applied_move.origin_payment_id or applied_move
            if kind == 'bill':
                applied_column = AMOUNT_COLUMNS[item['kind']]
                amount = item['amount'] if applied_column == 'amount' else -item['amount']
            else:
                applied_column = column
                amount = -sign * item['amount']
            inactive = item.get('inactive_company')
            reference = _('Compañía %s', applied_move.company_id.name) if inactive else applied_move.ref
            lines.append({
                'id': report._get_generic_line_id(
                    applied_record._name, applied_record.id, parent_line_id=line_id, markup=item['kind']),
                'parent_id': line_id, 'name': f"{labels[item['kind']]} · {applied_move.name}", 'level': 8,
                'class': 'o_vendor_documents_applied', **({} if inactive else {'caret_options': applied_record._name}),
                'columns': self._statement_columns(report, options, {
                    'date': applied_move.invoice_date or applied_move.date,
                    'ref': ' · '.join(filter(None, (
                        reference, self._statement_original(item['kind'], item['originals'])))),
                    applied_column: currency.round(amount),
                }, currency),
            })
        return lines

    def _statement_pending_lines(self, report, options, parent_line_id, item, currency):
        payment = item['payment']
        line_id = report._get_generic_line_id(
            'account.payment', payment.id, parent_line_id=parent_line_id, markup='pending')
        lines = [{
            'id': line_id, 'parent_id': parent_line_id, 'name': payment.name, 'level': 4,
            'caret_options': 'account.payment', 'class': 'o_vendor_statement_pending',
            'columns': self._statement_columns(report, options, {
                'date': payment.date, 'in_process': currency.round(item['amount']),
                'ref': ' · '.join(filter(None, (
                    _('Validado sin asiento') if payment.state == 'paid' else '',
                    *self._statement_payment_reference(payment),
                    self._statement_original(None, [item['original']] if item['original'] else []),
                ))),
            }, currency),
        }]
        for applied in item['applications']:
            move = applied['move']
            name = _('Nota de crédito') if move.move_type == 'in_refund' else _('Factura')
            lines.append({
                'id': report._get_generic_line_id('account.move', move.id, parent_line_id=line_id, markup='pending'),
                'parent_id': line_id, 'name': f'{name} · {move.name}', 'level': 8,
                'class': 'o_vendor_documents_applied', 'caret_options': 'account.move',
                'columns': self._statement_columns(report, options, {
                    'date': move.invoice_date or move.date, 'ref': move.ref, 'in_process': applied['amount'],
                }, currency),
            })
        if item.get('unapplied'):
            lines.append({
                'id': report._get_generic_line_id(None, None, parent_line_id=line_id, markup='unapplied'),
                'parent_id': line_id, 'name': _('Sin aplicar'), 'level': 8, 'class': 'o_vendor_documents_applied',
                'columns': self._statement_columns(report, options, {'in_process': item['unapplied']}, currency),
            })
        return lines

    def _statement_original(self, kind, originals):
        """Importe en su propia moneda de lo aplicado entre monedas distintas."""
        amounts = defaultdict(float)
        for currency_id, amount in originals:
            amounts[currency_id] += amount
        text = ', '.join(
            f'{currency.name} {currency.round(amount):,.{currency.decimal_places}f}'
            for currency_id, amount in amounts.items()
            for currency in self.env['res.currency'].browse(currency_id)
        )
        if not text:
            return ''
        return _('Pagado con %s', text) if kind in ('payment', 'advance') else _('Importe original %s', text)

    def _statement_bill_values(self, options, move, document):
        date_to = fields.Date.to_date(options['date']['date_to'])
        currency = move.currency_id
        installments = sorted(document['installments'], key=lambda item: item['due'])
        due = next((item['due'] for item in installments if currency.compare_amounts(item['balance'], 0) > 0),
                   installments[-1]['due'])
        reference = [move.ref]
        if document['balance'] > 0 and due < date_to:
            reference.append(_('Vencida hace %s días', (date_to - due).days))
        invoice_date = move.invoice_date or move.date
        if (invoice_date.year, invoice_date.month) != (move.date.year, move.date.month):
            reference.append(_('Fecha contable %s', format_date(self.env, move.date)))
        applied = defaultdict(float)
        for item in document['applications']:
            if item['kind'] in ('payment', 'advance', 'credit_note'):
                applied[AMOUNT_COLUMNS[item['kind']]] -= item['amount']
        return {
            'date': invoice_date, 'due': due, 'ref': ' · '.join(filter(None, reference)),
            'untaxed': move.amount_untaxed, 'tax': move.amount_tax,
            **{column: currency.round(applied[column]) for column in ('paid', 'advance', 'credit_note')},
        }

    def _statement_payment_reference(self, payment):
        # Se leen con permisos elevados: el grupo de solo lectura no tiene acceso a los pagos agrupados.
        payment = payment.sudo()
        folios = ', '.join(payment.monthly_vendor_group_ids.mapped('name'))
        return [
            _('Grupo %s', folios) if folios else '', payment.monthly_vendor_payment_kind,
            payment.journal_id.display_name, payment.l10n_mx_edi_payment_method_id.display_name,
        ]

    def _statement_reference(self, move, document):
        payment = move.origin_payment_id
        if payment:
            parts = self._statement_payment_reference(payment)
        else:
            parts = [move.ref, move.journal_id.display_name if document['kind'] != 'credit_note' else '']
        parts.append(self._statement_original(
            document['kind'], [document['original']] if document['original'] else []))
        return ' · '.join(filter(None, parts))
