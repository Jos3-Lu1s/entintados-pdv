import { Component, useState, onWillRender, onWillStart } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import { formatPoints } from "@entintados_pdv/app/utils/tint_points";
import { tintEffectiveAgreement } from "@entintados_pdv/app/utils/agreement_rules";
import { formatDiscountPercent } from "@entintados_pdv/app/utils/origin_badge";
import {
    formulaDoses,
    resolvePresentationRange,
    computeTintedPriceDetails,
    orderPricelist,
    extractionLiters,
} from "@entintados_pdv/app/utils/tint_order";
import {
    capacityPercent,
    capacityPoints,
    generateOtherSizes,
    notifyGenerateError,
    notifyGeneratedSizes,
} from "@entintados_pdv/app/utils/tint_catalog";
import { TintCreateColorPopup } from "@entintados_pdv/app/components/tint_create_color_popup/tint_create_color_popup";

/**
 * Diálogo para seleccionar el color y fórmula sobre una base.
 */
export class TintFormulaPopup extends Component {
    static template = "entintados_pdv.TintFormulaPopup";
    static components = { Dialog };
    static props = {
        title: { type: String, optional: true },
        baseProduct: { optional: true },
        baseTypeId: { optional: true },
        sizeId: { optional: true },
        initialColorId: { optional: true },
        containers: { type: Number, optional: true },
        onBack: { type: Function, optional: true },
        getPayload: { type: Function, optional: true },
        close: Function,
    };
    static defaultProps = {
        title: _t("Configurar entintado"),
        baseProduct: false,
        baseTypeId: false,
        sizeId: false,
        initialColorId: false,
        containers: 1,
    };

    setup() {
        this.pos = useService("pos");
        this.dialog = useService("dialog");
        this.notification = useService("notification");

        this.state = useState({
            search: "",
            colorId: this.props.initialColorId || false,
            extractionDone: false,
            isGeneratingSizes: false,
        });

        // La base y la presentación son fijas mientras el diálogo está abierto.
        this._capacityPoints = capacityPoints(this.pos, this.props.baseTypeId, this.props.sizeId);
        // Valores que la plantilla consulta varias veces: se calculan una vez por render.
        this._renderCache = {};
        onWillRender(() => {
            this._renderCache = {};
        });

        // Carga bajo demanda de fórmulas para la base y presentación.
        onWillStart(async () => {
            await this.loadFormulasForLine();
        });
    }

    /** Calcula `compute()` una sola vez por render para el color seleccionado. */
    _cached(key, compute) {
        const cacheKey = `${key}:${this.state.colorId}`;
        if (!(cacheKey in this._renderCache)) {
            this._renderCache[cacheKey] = compute();
        }
        return this._renderCache[cacheKey];
    }

    async loadFormulasForLine() {
        if (!this.props.baseTypeId || !this.props.sizeId) {
            return;
        }
        await this.pos.data.callRelated("tint.color.formula", "get_pos_formulas", [
            this.pos.config.id,
            [
                ["base_type_id", "=", this.props.baseTypeId],
                ["size_id", "=", this.props.sizeId],
            ],
        ]);
    }

    async openCreateColor() {
        const payload = await makeAwaitable(this.dialog, TintCreateColorPopup, {
            baseTypeId: this.props.baseTypeId || false,
            sizeId: this.props.sizeId || false,
        });
        if (payload?.colorId) {
            await this.loadFormulasForLine();
            this.selectColor(payload.colorId);
        }
    }

    async generateOtherSizes() {
        if (!this.selectedFormula || this.state.isGeneratingSizes) {
            return;
        }
        this.state.isGeneratingSizes = true;
        try {
            const result = await generateOtherSizes(this.pos, [this.selectedFormula.id]);
            notifyGeneratedSizes(
                this.notification,
                result,
                _t("No había presentaciones pendientes por generar para esta fórmula.")
            );
        } catch (error) {
            notifyGenerateError(this.notification, error);
        } finally {
            this.state.isGeneratingSizes = false;
        }
    }

    formatCurrency(amount) {
        return this.env.utils.formatCurrency(amount);
    }

    formatPoints(total) {
        return formatPoints(total);
    }

    get baseType() {
        return this.props.baseTypeId
            ? this.pos.models["tint.base.type"].get(this.props.baseTypeId)
            : null;
    }

    get size() {
        return this.props.sizeId
            ? this.pos.models["tint.size"].get(this.props.sizeId)
            : null;
    }

    /** Capacidad máxima en puntos para la base y presentación seleccionadas. */
    get capacityPoints() {
        return this._capacityPoints;
    }

    /** Fórmulas compatibles con la base y presentación actuales. */
    get formulasForLine() {
        return this._cached("formulasForLine", () =>
            this.pos.models["tint.color.formula"]
                .getAll()
                .filter(
                    (f) =>
                        f.base_type_id?.id === this.props.baseTypeId &&
                        f.size_id?.id === this.props.sizeId
                )
        );
    }

    /** Colores disponibles para la base y presentación actuales, filtrados por búsqueda. */
    get availableColors() {
        const term = this.state.search.trim().toLowerCase();
        const unique = new Map(
            this.formulasForLine.filter((f) => f.color_id).map((f) => [f.color_id.id, f.color_id])
        );
        // Incluye el color seleccionado aunque aún no tenga fórmula para la línea.
        const selected = this.selectedColor;
        if (selected) {
            unique.set(selected.id, selected);
        }
        let list = [...unique.values()];
        if (term) {
            list = list.filter(
                (c) =>
                    (c.name || "").toLowerCase().includes(term) ||
                    (c.code || "").toLowerCase().includes(term)
            );
        }
        return list.sort((a, b) => (a.name || "").localeCompare(b.name || ""));
    }

    get baseCommercialClassification() {
        const base = this.props.baseProduct;
        const template = base?.product_tmpl_id || base;
        return [template?.scheme_id?.name, template?.lines_product_id?.name].filter(Boolean).join(" · ");
    }

    get presentationRange() {
        if (!this.pos?.models?.["lines.product.presentation"] || !this.size || !this.props.baseProduct) {
            return null;
        }
        const range = resolvePresentationRange(this.pos, this.props.baseProduct);
        return range.hasRange
            ? {
                  price_min: range.priceMin,
                  price_max: range.priceMax,
                  price_osel: range.priceOsel,
              }
            : null;
    }

    get selectedFormula() {
        if (!this.state.colorId) {
            return null;
        }
        return this._cached(
            "selectedFormula",
            () => this.formulasForLine.find((f) => f.color_id?.id === this.state.colorId) || null
        );
    }

    get selectedColor() {
        return this.state.colorId
            ? this.pos.models["tint.color"].get(this.state.colorId)
            : null;
    }

    /** Dosis de colorante de la fórmula seleccionada. */
    get doses() {
        return this._cached("doses", () =>
            this.selectedFormula ? formulaDoses(this.pos, this.selectedFormula) : []
        );
    }

    get tintedPriceDetails() {
        if (!this.selectedFormula || !this.props.baseProduct) {
            return null;
        }
        return this._cached("tintedPriceDetails", () => {
            const order = this.pos.getOrder();
            return computeTintedPriceDetails(
                this.pos,
                this.props.baseProduct,
                this.selectedFormula,
                order?.getPartner(),
                this.doses,
                { pricelist: orderPricelist(order), containers: this.props.containers }
            );
        });
    }

    get listPrice() {
        return this.tintedPriceDetails?.listPrice ?? this.basePrice + this.colorantsPrice;
    }

    get isFixedAgreement() {
        return Boolean(this.tintedPriceDetails?.isFixedPrice);
    }

    /** Renglón de la regla de tarifa: «Tarifa «X»: <regla>» y su efecto sobre el precio de lista. */
    get pricelistRow() {
        const rule = this.tintedPriceDetails?.pricelistRule;
        if (!rule) {
            return null;
        }
        return {
            label: _t("Tarifa «%(pricelist)s»: %(rule)s", {
                pricelist: orderPricelist(this.pos.getOrder())?.name || "",
                rule: rule.name || "",
            }),
            difference: this.tintedPriceDetails.theoreticalPrice - this.listPrice,
        };
    }

    /** Precio fijo de acuerdo de la base, que reemplaza su precio de lista, o `false`. */
    get baseFixedPrice() {
        return this.tintedPriceDetails?.baseFixedPrice || false;
    }

    /**
     * Renglón del acuerdo de descuento que tomará la línea: «Acuerdo Entintado · 10%», «Acuerdo
     * Cliente · 10%» o, el de la base, «Acuerdo de la base: Producto 10% (8% del entintado)»;
     * lo que descuenta por envase y el precio neto. Va aparte del precio a cobrar, como el
     * descuento de la línea.
     */
    get agreementDiscountRow() {
        const details = this.tintedPriceDetails;
        if (!details) {
            return null;
        }
        const listTotal = details.listBasePrice + details.colorantsPrice;
        const share = listTotal > 0 ? details.listBasePrice / listTotal : 0;
        const agreement = tintEffectiveAgreement(details.agreement, share, this.pos.models);
        if (agreement.type !== "discount") {
            return null;
        }
        const amount = (this.finalPrice * Number(agreement.discount || 0)) / 100;
        const label =
            agreement.scope === "base"
                ? _t("Acuerdo de la base: %(name)s %(discount)s (%(effective)s del entintado)", {
                      name: agreement.baseName,
                      discount: formatDiscountPercent(agreement.baseDiscount),
                      effective: formatDiscountPercent(agreement.discount),
                  })
                : _t("Acuerdo %(agreement)s", { agreement: agreement.originLabel });
        return { label, amount, netPrice: this.finalPrice - amount };
    }

    get isPricelistFixed() {
        return this.priceStatus === "pricelist_fixed";
    }

    get basePrice() {
        return (
            this.tintedPriceDetails?.basePrice ??
            this.props.baseProduct?.lst_price ??
            this.props.baseProduct?.product_tmpl_id?.list_price ??
            0
        );
    }

    get colorantsPrice() {
        return this.tintedPriceDetails?.colorantsPrice ?? 0;
    }

    get theoreticalPrice() {
        return this.tintedPriceDetails
            ? this.tintedPriceDetails.theoreticalPrice
            : this.basePrice + this.colorantsPrice;
    }

    get finalPrice() {
        return this.tintedPriceDetails
            ? this.tintedPriceDetails.finalPrice
            : this.theoreticalPrice;
    }

    get priceStatus() {
        return this.tintedPriceDetails ? this.tintedPriceDetails.status : "normal";
    }

    get isAdjustedMin() {
        return this.priceStatus === "adjusted_min";
    }

    get isAdjustedMax() {
        return this.priceStatus === "adjusted_max";
    }

    get totalPoints() {
        return this.selectedFormula ? this.selectedFormula.total_points : 0;
    }

    get capacityPercent() {
        return capacityPercent(this.totalPoints, this.capacityPoints);
    }

    get isOverCapacity() {
        return this.capacityPoints > 0 && this.totalPoints > this.capacityPoints;
    }

    get requiresExtraction() {
        return Boolean(this.baseType?.requires_extraction);
    }

    /** Litros a extraer según el porcentaje de la base y volumen del envase. */
    get extractionLiters() {
        return extractionLiters(this.baseType, this.size);
    }

    get canConfirm() {
        if (!this.selectedFormula) {
            return false;
        }
        if (this.requiresExtraction && !this.state.extractionDone) {
            return false;
        }
        return true;
    }

    selectColor(colorId) {
        this.state.colorId = colorId;
        this.state.extractionDone = false;
    }

    /** Retorna el color y fórmula seleccionados al llamador y cierra el diálogo. */
    confirm() {
        if (!this.canConfirm) {
            return;
        }
        this.props.getPayload?.({
            colorId: this.state.colorId,
            formulaId: this.selectedFormula.id,
            extractionDone: this.state.extractionDone,
        });
        this.props.close();
    }

    cancel() {
        this.props.close();
    }

    back() {
        this.props.onBack();
        this.props.close();
    }
}
