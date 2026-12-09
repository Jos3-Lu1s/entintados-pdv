
import { Component, onWillRender, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { usePos } from "@point_of_sale/app/hooks/pos_hook";
import { formatPoints } from "@entintados_pdv/app/utils/tint_points";
import {
    computeTintedPriceDetails,
    orderPricelist,
    formulaDoses,
} from "@entintados_pdv/app/utils/tint_order";
import { addTintedFromCard } from "@entintados_pdv/app/utils/tint_flow";
import {
    galleryColorIds,
    generateOtherSizes,
    notifyGenerateError,
    notifyGeneratedSizes,
    sortedGalleries,
} from "@entintados_pdv/app/utils/tint_catalog";
import { TintTable } from "@entintados_pdv/app/components/tint_table/tint_table";
import { requiresPosStock } from "@entintados_pdv/app/utils/pos_stock";

const COLOR_COLUMNS = [
    { label: "Código", class: "text-nowrap", style: "width: 120px;" },
    { label: "Color" },
    { label: "Galería", class: "text-nowrap", style: "width: 160px;" },
    { label: "Bases disponibles" },
];

const BASE_COLUMNS = [
    { label: "Código", class: "text-nowrap", style: "width: 120px;" },
    { label: "Base a dispensar" },
    { label: "Tipo de base", class: "text-nowrap", style: "width: 130px;" },
    { label: "Presentación", class: "text-nowrap", style: "width: 130px;" },
    { label: "Dosis fórmula", class: "text-end text-nowrap", style: "width: 130px;" },
    { label: "Existencias", class: "text-end text-nowrap", style: "width: 120px;" },
    { label: "Precio", class: "text-end text-nowrap", style: "width: 120px;" },
];

const textMatches = (term, ...values) =>
    values.some((value) => (value || "").toLowerCase().includes(term));

/**
 * Panel de entintado. Permite seleccionar color, filtrar por galería,
 * presentación y tipo de base, y elegir la base a dispensar mediante TintTable.
 */
export class TintPanel extends Component {
    static template = "entintados_pdv.TintPanel";
    static components = { TintTable };
    // Estado de navegación compartido con la barra de pestañas (ProductScreen).
    static props = { uiState: Object };

    setup() {
        this.pos = usePos();
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this._loadedColorIds = new Set();
        this.panelState = useState({
            isGeneratingSizes: false,
            showTechnicalDetails: false,
            stockFilter: null,
        });
        // Modo debug para diagnósticos del catálogo.
        this.isDebug = Boolean(odoo.debug);
        // Valores derivados que la plantilla consulta varias veces: se calculan una vez por render.
        onWillRender(() => {
            this._renderCache = {};
        });
        this._renderCache = {};
    }

    /** Calcula `compute()` una sola vez por render bajo la llave indicada. */
    _cached(key, compute) {
        if (!(key in this._renderCache)) {
            this._renderCache[key] = compute();
        }
        return this._renderCache[key];
    }

    /** Estado de navegación (galería, color, filtros), propiedad del padre. */
    get ui() {
        return this.props.uiState;
    }

    // Columnas de tablas

    get colorColumns() {
        return COLOR_COLUMNS;
    }

    get baseColumns() {
        return BASE_COLUMNS;
    }

    /** Galería seleccionada (fija durante el listado de colores). */
    get selectedGallery() {
        return this.ui.galleryId ? this.pos.models["tint.gallery"].get(this.ui.galleryId) : null;
    }

    // Diagnóstico del catálogo

    get catalogStats() {
        if (!this.isDebug) {
            return [];
        }
        const count = (model) => this.pos.models[model]?.getAll?.().length ?? null;
        return [
            { label: "Galerías", value: count("tint.gallery") },
            { label: "Presentaciones", value: count("tint.size") },
            { label: "Tipos de base", value: count("tint.base.type") },
            { label: "Colores", value: count("tint.color") },
            { label: "Fórmulas", value: count("tint.color.formula") },
            { label: "Dosis", value: count("tint.color.formula.line") },
        ];
    }

    /** Modelos no cargados en el cliente. */
    get missingModels() {
        return this.catalogStats.filter((stat) => stat.value === null);
    }

    /** Fórmulas sin galería asignada (solo evaluado en modo debug). */
    get formulasWithoutGallery() {
        if (!this.isDebug || !this.pos.models["tint.gallery"].getAll().length) {
            return 0;
        }
        return this.formulas.filter((formula) => !this.galleryForFormula(formula)).length;
    }

    galleryForFormula(formula) {
        return formula.gallery_id;
    }

    // Catálogo base

    get formulas() {
        return this.pos.models["tint.color.formula"].getAll();
    }

    get formulaCount() {
        return this.formulas.length;
    }

    // Paso 1: galería

    /** Galerías disponibles ordenadas por secuencia y nombre. */
    get galleryOptions() {
        return this._cached("galleryOptions", () => sortedGalleries(this.pos));
    }

    /** Selecciona la galería y carga los ids de sus colores. */
    async selectGallery(id) {
        if (!this.pos.requireCustomer()) {
            return;
        }
        this.changeGallery();
        this.ui.galleryId = id;
        await this.loadGalleryColors(id);
    }

    /** Carga los IDs de colores con fórmulas en la galería. */
    async loadGalleryColors(galleryId) {
        if (!galleryId) {
            return;
        }
        this.ui.loadingColors = true;
        try {
            this.ui.galleryColorIds = await galleryColorIds(this.pos, galleryId);
        } finally {
            this.ui.loadingColors = false;
        }
    }

    // Paso 2: color

    /** Término de búsqueda del POS. */
    get searchTerm() {
        return (this.pos.searchProductWord || "").trim().toLowerCase();
    }

    /** Colores disponibles en la galería filtrados por búsqueda. */
    get colors() {
        if (!this.ui.galleryId) {
            return [];
        }
        return this._cached("colors", () => {
            const term = this.searchTerm;
            const allowed = new Set(this.ui.galleryColorIds);
            return this.pos.models["tint.color"]
                .getAll()
                .filter(
                    (color) =>
                        allowed.has(color.id) && (!term || textMatches(term, color.name, color.code))
                )
                .sort((a, b) => (a.name || "").localeCompare(b.name || ""));
        });
    }

    get selectedColor() {
        return this.ui.colorId ? this.pos.models["tint.color"].get(this.ui.colorId) : null;
    }

    async selectColor(id) {
        if (!this.pos.requireCustomer()) {
            return;
        }
        // Conserva la galería y reinicia filtros de presentación y tipo de base.
        this.clearColor();
        this.ui.colorId = id;
        await this.loadColorFormulas(id);
    }

    /** Carga bajo demanda las fórmulas del color indicado. */
    async loadColorFormulas(colorId) {
        if (!colorId || this._loadedColorIds.has(colorId)) {
            return;
        }
        this.ui.loadingFormulas = true;
        try {
            await this.pos.data.callRelated("tint.color.formula", "get_pos_formulas", [
                this.pos.config.id,
                [["color_id", "=", colorId]],
            ]);
            this._loadedColorIds.add(colorId);
            this.ui.formulasVersion++;
        } finally {
            this.ui.loadingFormulas = false;
        }
    }

    /** Limpia la selección de color y sus filtros conservando la galería. */
    clearColor() {
        this.panelState.showTechnicalDetails = false;
        Object.assign(this.ui, {
            colorId: null,
            sizeIds: [],
            baseTypeIds: [],
        });
        this.pos.searchProductWord = "";
    }

    /** Limpia la selección de galería y regresa al paso 1. */
    changeGallery() {
        this.clearColor();
        Object.assign(this.ui, {
            galleryId: null,
            galleryColorIds: [],
        });
    }

    get canGenerateOtherSizesForColor() {
        return Boolean(this.ui.colorId && this.colorFormulas.length > 0);
    }

    /** Genera fórmulas para las demás presentaciones compatibles del color seleccionado. */
    async generateOtherSizesForColor() {
        if (!this.pos.requireCustomer()) {
            return;
        }
        if (!this.canGenerateOtherSizesForColor || this.panelState.isGeneratingSizes) {
            return;
        }
        this.panelState.isGeneratingSizes = true;
        try {
            const result = await generateOtherSizes(
                this.pos,
                this.colorFormulas.map((f) => f.id)
            );
            this.ui.formulasVersion++;
            notifyGeneratedSizes(
                this.notification,
                result,
                _t("No había presentaciones pendientes por generar para este color.")
            );
        } catch (error) {
            notifyGenerateError(this.notification, error);
        } finally {
            this.panelState.isGeneratingSizes = false;
        }
    }

    // Paso 3: filtros en cascada de la base

    /** Fórmulas asociadas al color seleccionado. */
    get colorFormulas() {
        // Reactividad ante carga bajo demanda.
        void this.ui.formulasVersion;
        if (!this.ui.colorId) {
            return [];
        }
        return this.formulas.filter((formula) => formula.color_id?.id === this.ui.colorId);
    }

    /** Fórmulas filtradas según el nivel de filtro aplicado. */
    formulasUpTo(level) {
        const { galleryId, sizeIds, baseTypeIds } = this.ui;
        return this.colorFormulas.filter((formula) => {
            if (level >= 1 && galleryId && this.galleryForFormula(formula)?.id !== galleryId) {
                return false;
            }
            if (level >= 2 && sizeIds.length && !sizeIds.includes(formula.size_id?.id)) {
                return false;
            }
            if (level >= 3 && baseTypeIds.length && !baseTypeIds.includes(formula.base_type_id?.id)) {
                return false;
            }
            return true;
        });
    }

    optionsFor(level, field, model, selectedIds) {
        const counts = new Map();
        for (const formula of this.formulasUpTo(level - 1)) {
            const record = formula[field];
            if (!record) {
                continue;
            }
            const baseCount = this.basesFor(formula.size_id?.id, formula.base_type_id?.id).length;
            if (!baseCount) {
                continue;
            }
            counts.set(record.id, (counts.get(record.id) || 0) + baseCount);
        }
        return this.pos.models[model]
            .getAll()
            .filter((record) => counts.has(record.id) || selectedIds.includes(record.id))
            .map((record) => ({ record, count: counts.get(record.id) || 0 }))
            .sort((a, b) => (a.record.sequence || 0) - (b.record.sequence || 0));
    }

    get hasActiveFilters() {
        return Boolean(this.ui.sizeIds.length || this.ui.baseTypeIds.length);
    }

    /** Niveles de filtro dentro del color seleccionado; `field` es la lista de `ui` que alterna. */
    get levels() {
        return this._cached("levels", () =>
            [
                {
                    key: "size",
                    field: "sizeIds",
                    label: "Presentación",
                    options: this.optionsFor(2, "size_id", "tint.size", this.ui.sizeIds),
                    selectedIds: this.ui.sizeIds,
                },
                {
                    key: "baseType",
                    field: "baseTypeIds",
                    label: "Tipo de base",
                    options: this.optionsFor(3, "base_type_id", "tint.base.type", this.ui.baseTypeIds),
                    selectedIds: this.ui.baseTypeIds,
                },
            ].filter((level) => level.options.length > 0)
        );
    }

    // Paso 3: bases concretas

    /** Productos base agrupados por presentación y tipo de base. */
    get _basesIndex() {
        return this._cached("basesIndex", () => {
            const index = new Map();
            for (const product of this.pos.models["product.product"].getAll()) {
                const tmpl = product.product_tmpl_id;
                if (tmpl?.tint_role !== "base") {
                    continue;
                }
                const key = `${tmpl.tint_size_id?.id}-${tmpl.tint_base_type_id?.id}`;
                if (!index.has(key)) {
                    index.set(key, []);
                }
                index.get(key).push(product);
            }
            return index;
        });
    }

    /** Obtiene productos base para una presentación y tipo de base. */
    basesFor(sizeId, baseTypeId) {
        return this._basesIndex.get(`${sizeId}-${baseTypeId}`) || [];
    }

    /** Tarjetas de bases disponibles para las fórmulas y filtros activos. */
    get cards() {
        if (!this.hasActiveFilters) {
            return [];
        }
        return this._cached("cards", () => {
            const term = this.searchTerm;
            const order = this.pos.getOrder();
            const pricing = { partner: order?.getPartner(), pricelist: orderPricelist(order) };
            const cards = [];
            for (const formula of this.formulasUpTo(3)) {
                const gallery = this.galleryForFormula(formula);
                let doses = null;
                for (const baseProduct of this.basesFor(formula.size_id?.id, formula.base_type_id?.id)) {
                    const defaultCode = this.defaultCode(baseProduct);
                    if (
                        term &&
                        !textMatches(
                            term,
                            baseProduct.display_name,
                            defaultCode,
                            formula.base_type_id?.name,
                            gallery?.name,
                            formula.size_id?.name
                        )
                    ) {
                        continue;
                    }
                    doses ??= formulaDoses(this.pos, formula);
                    cards.push(this.buildCard(formula, baseProduct, doses, pricing));
                }
            }
            return cards.sort(
                (a, b) =>
                    (a.baseProduct.display_name || "").localeCompare(b.baseProduct.display_name || "") ||
                    a.price - b.price
            );
        });
    }

    defaultCode(baseProduct) {
        return baseProduct.default_code || baseProduct.product_tmpl_id?.default_code || "";
    }

    buildCard(formula, baseProduct, doses, { partner, pricelist }) {
        const priceDetails = computeTintedPriceDetails(this.pos, baseProduct, formula, partner, doses, {
            pricelist,
        });
        const template = baseProduct.product_tmpl_id || baseProduct;
        return {
            key: `${formula.id}-${baseProduct.id}`,
            formula,
            baseProduct,
            defaultCode: this.defaultCode(baseProduct),
            classification: [template.scheme_id?.name, template.lines_product_id?.name].filter(Boolean).join(" · "),
            color: formula.color_id,
            gallery: this.galleryForFormula(formula),
            baseType: formula.base_type_id,
            size: formula.size_id,
            doses,
            totalPoints: doses.reduce((acc, dose) => acc + dose.points, 0),
            price: priceDetails.finalPrice,
            theoreticalPrice: priceDetails.theoreticalPrice,
            priceStatus: priceDetails.status,
            pricelistLabel: priceDetails.pricelistLabel,
            range: priceDetails.range,
        };
    }

    // Diagnóstico de resolución de bases

    comboLabel(size, baseType) {
        return [size?.name, baseType?.name]
            .map((part) => part || "(sin definir)")
            .join(" · ");
    }

    /** Fórmulas filtradas cuya combinación de presentación y tipo de base no tiene producto base. */
    get _unsellableFormulas() {
        if (!this.hasActiveFilters) {
            return [];
        }
        return this._cached("unsellableFormulas", () =>
            this.formulasUpTo(3).filter(
                (f) => !this.basesFor(f.size_id?.id, f.base_type_id?.id).length
            )
        );
    }

    /** Combinaciones requeridas por las fórmulas del color sin producto base disponible. */
    get missingCombos() {
        const seen = new Map();
        for (const formula of this._unsellableFormulas) {
            const key = [formula.size_id?.id, formula.base_type_id?.id].join("-");
            if (!seen.has(key)) {
                seen.set(key, this.comboLabel(formula.size_id, formula.base_type_id));
            }
        }
        return [...seen.values()];
    }

    get unsellableCount() {
        return this._unsellableFormulas.length;
    }

    /** Productos base cargados en el POS con su combinación de presentación y tipo. */
    get loadedBases() {
        return this._cached("loadedBases", () =>
            [...this._basesIndex.values()].flat().map((product) => {
                const tmpl = product.product_tmpl_id;
                return {
                    id: product.id,
                    name: product.display_name,
                    combo: this.comboLabel(tmpl.tint_size_id, tmpl.tint_base_type_id),
                };
            })
        );
    }

    /** Alterna la visibilidad del bloque de diagnóstico técnico de bases. */
    toggleTechnicalDetails() {
        this.panelState.showTechnicalDetails = !this.panelState.showTechnicalDetails;
    }

    // Existencias de las bases

    toggleStockFilter(mode) {
        this.panelState.stockFilter = this.panelState.stockFilter === mode ? null : mode;
    }

    /** Unidades por plantilla ya agregadas en la orden actual. */
    get _qtyInOrderByTmpl() {
        return this._cached("qtyInOrderByTmpl", () => {
            const qtyByTmpl = new Map();
            for (const line of this.pos.getOrder()?.lines || []) {
                const tmplId = line.product_id?.product_tmpl_id?.id;
                if (!line.is_reward_line && tmplId) {
                    qtyByTmpl.set(tmplId, (qtyByTmpl.get(tmplId) || 0) + Number(line.qty || 0));
                }
            }
            return qtyByTmpl;
        });
    }

    /** Existencias disponibles = cargadas − unidades del mismo producto ya en la orden actual. */
    getAvailableQty(baseProduct) {
        const tmpl = baseProduct?.product_tmpl_id;
        const stock = Number(tmpl?.pos_stock_qty || 0);
        const inOrder = this._qtyInOrderByTmpl.get(tmpl?.id) || 0;
        return Number((stock - inOrder).toFixed(3));
    }

    isBaseStorable(baseProduct) {
        return Boolean(baseProduct?.product_tmpl_id?.is_storable);
    }

    isBaseOutOfStock(baseProduct) {
        const tmpl = baseProduct?.product_tmpl_id;
        return (
            Boolean(tmpl) &&
            requiresPosStock(tmpl) &&
            this.getAvailableQty(baseProduct) <= 0 &&
            !this.pos.getOrder()?.preset_id?.is_return
        );
    }

    /** Con existencias: disponible > 0. Sin existencias: controlado con disponible <= 0. */
    matchesStockFilter(baseProduct, mode) {
        const qty = this.getAvailableQty(baseProduct);
        return mode === "in_stock"
            ? qty > 0
            : requiresPosStock(baseProduct.product_tmpl_id) && qty <= 0;
    }

    /** Tarjetas de bases con el filtro de existencias aplicado. */
    get displayCards() {
        const mode = this.panelState.stockFilter;
        const cards = this.cards;
        return mode ? cards.filter((c) => this.matchesStockFilter(c.baseProduct, mode)) : cards;
    }

    // Interacción

    /** Agrega o quita `id` de la lista de filtros `field` (`sizeIds` o `baseTypeIds`). */
    selectLevel(field, id) {
        const ids = this.ui[field];
        this.ui[field] = ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id];
    }

    clearFilters() {
        // Reinicia los filtros de presentación y tipo de base.
        this.ui.sizeIds = [];
        this.ui.baseTypeIds = [];
    }

    async addCard(card) {
        if (this.ui.addingProduct) {
            return;
        }
        this.ui.addingProduct = true;
        try {
            await addTintedFromCard(this, {
                baseProduct: card.baseProduct,
                formula: card.formula,
                color: card.color,
            });
        } finally {
            this.ui.addingProduct = false;
        }
    }

    // Formato

    formatPoints(points) {
        return formatPoints(points);
    }

    formatPrice(amount) {
        return this.env.utils.formatCurrency(amount);
    }
}
