from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError


class PaymentJournalRoute(models.Model):
    _name = 'osel.payment.journal.route'
    _description = 'Diarios por tipo de pago'
    _inherit = ['mail.thread']
    _check_company_auto = True
    _order = 'company_id, commercial_scope'

    name = fields.Char(string='Nombre', compute='_compute_name')
    company_id = fields.Many2one(
        'res.company', string='Compañía', required=True, tracking=True,
        default=lambda self: self.env.company, ondelete='restrict', copy=False,
    )
    commercial_scope = fields.Selection(
        [('standard', 'Operación de sucursal'), ('direct', 'Ventas directas')],
        string='Unidad comercial', required=True, default='standard',
        tracking=True, copy=False,
    )
    journal_pue_id = fields.Many2one(
        'account.journal', string='Diario PUE (Contado)', tracking=True,
        check_company=True, ondelete='restrict',
        domain="[('type', '=', 'sale'), ('company_id', '=', company_id), ('active', '=', True)]",
    )
    journal_ppd_id = fields.Many2one(
        'account.journal', string='Diario PPD (Crédito)', tracking=True,
        check_company=True, ondelete='restrict',
        domain="[('type', '=', 'sale'), ('company_id', '=', company_id), ('active', '=', True)]",
    )
    active = fields.Boolean(string='Activo', default=True, required=True, tracking=True)
    enabled = fields.Boolean(string='Habilitada', default=False, tracking=True, copy=False)
    deletion_protected = fields.Boolean(
        string='Protegida contra eliminación', default=False, required=True,
        readonly=True, copy=False, tracking=True,
        help='Se protege al habilitar por primera vez. Los registros anteriores '
             'a este control se protegen por precaución.',
    )

    _enabled_lifecycle = models.Constraint(
        'CHECK(enabled IS NOT TRUE OR (active IS TRUE AND deletion_protected IS TRUE))',
        'Una configuración habilitada debe estar activa y protegida contra eliminación.',
    )

    _unique_scope = models.Constraint(
        'UNIQUE(company_id, commercial_scope)',
        'Ya existe una configuración para esta compañía y unidad comercial.',
    )
    _distinct_journals = models.Constraint(
        'CHECK(journal_pue_id IS NULL OR journal_ppd_id IS NULL OR journal_pue_id <> journal_ppd_id)',
        'Los diarios PUE y PPD deben ser diferentes.',
    )
    _complete_enabled = models.Constraint(
        'CHECK(NOT enabled OR (journal_pue_id IS NOT NULL AND journal_ppd_id IS NOT NULL))',
        'La configuración habilitada requiere ambos diarios.',
    )
    # Un diario no puede pertenecer a dos perfiles habilitados, ni siquiera
    # cruzando columnas PUE/PPD. PostgreSQL 17, sin extensiones adicionales.
    _exclusive_active_journals = models.Constraint(
        "EXCLUDE USING gist ((int8multirange("
        "int8range(journal_pue_id::bigint, journal_pue_id::bigint, '[]'), "
        "int8range(journal_ppd_id::bigint, journal_ppd_id::bigint, '[]'))) WITH &&) "
        "WHERE (enabled)",
        'Un diario no puede utilizarse en más de una configuración habilitada.',
    )

    @api.depends('company_id.name', 'commercial_scope')
    def _compute_name(self):
        labels = dict(self._fields['commercial_scope']._description_selection(self.env))
        for route in self:
            route.name = ' - '.join(filter(None, [
                route.company_id.name, labels.get(route.commercial_scope),
            ]))

    @api.model
    def _dj_feature_enabled(self):
        manager = self.env.ref('entintados_pdv.group_dj_manager').sudo()
        marker = self.env.ref('entintados_pdv.group_dj_enabled_marker').sudo()
        return marker in manager.implied_ids

    @api.model
    def _dj_can_manage(self):
        user = self.env.user
        return (
            user.has_group('base.group_user')
            and user.has_group('account.group_account_manager')
            and user.has_group('entintados_pdv.group_dj_manager')
            and user.has_group('entintados_pdv.group_dj_enabled_marker')
            and self._dj_feature_enabled()
        )

    def _check_access(self, operation):
        # Solo para este modelo. La regla global aplica el selector de compañías.
        # No dependemos de un dominio de ir.rule cacheado para el interruptor.
        if not self.env.su and not self._dj_can_manage():
            return self, lambda: AccessError(self.env._(
                'No tiene autorización para administrar diarios por tipo de pago '
                'o la funcionalidad está desactivada.'
            ))
        return super()._check_access(operation)

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        defaults = self.default_get(['company_id', 'active', 'enabled'])
        allowed = self.env.companies.ids if not self.env.su else None
        prepared = []
        for incoming in vals_list:
            vals = dict(incoming)
            if 'deletion_protected' in vals:
                raise AccessError(_('La protección contra eliminación es administrada por el sistema.'))
            if allowed is not None and vals.get('company_id', defaults.get('company_id')) not in allowed:
                raise AccessError(_('Seleccione una compañía autorizada y activa.'))
            # Make effective defaults explicit: RPC context and ir.default cannot
            # bypass the automatic protection or enabled/active invariant.
            vals['active'] = self._fields['active'].convert_to_cache(
                vals.get('active', defaults.get('active', True)), self)
            vals['enabled'] = self._fields['enabled'].convert_to_cache(
                vals.get('enabled', defaults.get('enabled', False)), self)
            if vals['enabled'] and not vals['active']:
                raise ValidationError(_('No puede habilitar una configuración archivada.'))
            vals['deletion_protected'] = vals['enabled']
            prepared.append(vals)
        return super().create(prepared)

    def _dj_lock_lifecycle(self):
        # Use native exclusive row locks to serialize activation and deletion,
        # including a concurrent archive/unarchive. Re-read after the lock.
        fields_to_lock = ['active', 'enabled', 'deletion_protected']
        self.flush_recordset(fields_to_lock)
        self.lock_for_update()
        self.invalidate_recordset(fields_to_lock, flush=False)

    def write(self, vals):
        self.check_access('write')
        vals = dict(vals)
        if 'deletion_protected' in vals:
            raise AccessError(_('La protección contra eliminación es administrada por el sistema.'))
        if 'active' in vals or 'enabled' in vals:
            self._dj_lock_lifecycle()
        for route in self:
            if (
                ('company_id' in vals and vals['company_id'] != route.company_id.id)
                or ('commercial_scope' in vals and vals['commercial_scope'] != route.commercial_scope)
            ):
                raise ValidationError(_(
                    'No puede cambiar la compañía o unidad comercial de una configuración existente.'
                ))
        if 'active' in vals:
            vals['active'] = self._fields['active'].convert_to_cache(vals['active'], self)
        if 'enabled' in vals:
            vals['enabled'] = self._fields['enabled'].convert_to_cache(vals['enabled'], self)
        if vals.get('enabled'):
            if vals.get('active') is False or any(not route.active for route in self):
                raise ValidationError(_('Desarchive la configuración antes de habilitarla.'))
            vals['deletion_protected'] = True
        if vals.get('active') is False:
            # Native action_archive() delegates to write(active=False).
            # Release the journal exclusion constraint, preserve all other data.
            vals['enabled'] = False
        # Native action_unarchive() only writes active=True. SQL guarantees an
        # archived profile was disabled; restoration therefore never enables it.
        return super().write(vals)

    def unlink(self):
        # Check before mail.thread.unlink(), which removes chatter before its
        # own super().unlink(). No RPC context flag may bypass this guard.
        self.check_access('unlink')
        self._dj_lock_lifecycle()
        if any(route.deletion_protected or route.enabled for route in self):
            raise UserError(_(
                'No puede eliminar una configuración protegida o anteriormente habilitada. '
                'Puede deshabilitarla o archivarla.'
            ))
        return super().unlink()

    def _dj_validate_journal(self, journal):
        self.ensure_one()
        if journal and (
            journal.company_id != self.company_id
            or journal.type != 'sale'
            or not journal.active
        ):
            raise ValidationError(_(
                'Seleccione un diario de ventas activo perteneciente exactamente a la compañía.'
            ))

    @api.constrains('journal_pue_id', 'journal_ppd_id')
    def _check_captured_journals(self):
        for route in self:
            route._dj_validate_journal(route.journal_pue_id)
            route._dj_validate_journal(route.journal_ppd_id)

    @api.constrains('enabled', 'journal_pue_id', 'journal_ppd_id', 'company_id', 'commercial_scope')
    def _check_enabled_route(self):
        for route in self.filtered('enabled'):
            route._dj_validate_journal(route.journal_pue_id)
            route._dj_validate_journal(route.journal_ppd_id)
            if not route.journal_pue_id or not route.journal_ppd_id:
                raise ValidationError(_('Configure los dos diarios antes de habilitar.'))
            if route.commercial_scope == 'direct':
                company = route.company_id.sudo()
                ordinary = company.branch_warehouse_id
                direct = company.direct_seller_warehouse_id
                if (
                    not ordinary or not direct or ordinary == direct
                    or not ordinary.active or not direct.active
                    or ordinary.company_id != company or direct.company_id != company
                ):
                    raise ValidationError(_(
                        'Configure primero almacenes activos y distintos para sucursal '
                        'y ventas directas en la misma compañía.'
                    ))
