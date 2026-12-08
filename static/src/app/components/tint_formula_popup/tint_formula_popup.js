import { Component, useState, onWillStart } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import { formatPoints } from "@entintados_pdv/app/utils/tint_points";
import {
    formulaDoses,
    resolvePresentationRange,
    computeTintedPriceDetails,
    orderPricelist,
} from "@entintados_pdv/app/utils/tint_order";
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

        // Carga bajo demanda de fórmulas para la base y presentación.
        onWillStart(async () => {
            await this.loadFormulasForLine();
        });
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
            let genRes = null;
            if (this.pos.orm && typeof this.pos.orm.call === "function") {
                genRes = await this.pos.orm.call(
                    "tint.color.formula",
                    "generate_other_sizes_pos",
                    [[this.selectedFormula.id], this.pos.config.id]
                );
            } else if (this.pos.data && typeof this.pos.data.call === "function") {
                genRes = await this.pos.data.call(
                    "tint.color.formula",
                    "generate_other_sizes_pos",
                    [[this.selectedFormula.id], this.pos.config.id]
                );
            }

            if (genRes?.data && this.pos.data?.models?.connectNewData) {
                this.pos.data.models.connectNewData(genRes.data);
            } else {
                if (genRes?.["tint.color.formula"]?.length && this.pos.models["tint.color.formula"]?.load) {
                    this.pos.models["tint.color.formula"].load(genRes["tint.color.formula"]);
                }
                if (genRes?.["tint.color.formula.line"]?.length && this.pos.models["tint.color.formula.line"]?.load) {
                    this.pos.models["tint.color.formula.line"].load(genRes["tint.color.formula.line"]);
                }
            }

            const createdCount = genRes?.created_count || 0;
            const createdNames = (genRes?.created_sizes || []).join(", ");
            const omittedSizes = genRes?.omitted_sizes || [];

            if (createdCount > 0 && omittedSizes.length > 0) {
                this.notification.add(
                    _t(
                        "Se generaron las presentaciones (%s), pero se omitieron por exceder la capacidad del envase: %s.",
                        createdNames || createdCount,
                        omittedSizes.join(", ")
                    ),
                    { type: "warning" }
                );
            } else if (createdCount > 0) {
                const msg = createdNames
                    ? _t("¡Se generaron las presentaciones exitosamente: %s!", createdNames)
                    : _t("¡Se generaron %s presentaciones adicionales exitosamente!", createdCount);
                this.notification.add(msg, { type: "success" });
            } else if (omittedSizes.length > 0) {
                this.notification.add(
                    _t(
                        "No se pudo generar ninguna presentación porque exceden la capacidad máxima del envase: %s.",
                        omittedSizes.join(", ")
                    ),
                    { type: "warning" }
                );
            } else {
                this.notification.add(
                    _t("No había presentaciones pendientes por generar para esta fórmula."),
                    { type: "info" }
                );
            }
        } catch (error) {
            console.error("Error al generar otras presentaciones:", error);
            const errorMsg = error?.data?.message || error?.message;
            this.notification.add(
                errorMsg || _t("No se pudieron generar las demás presentaciones."),
                { type: "danger" }
            );
        } finally {
            this.state.isGeneratingSizes = false;
        }
    }

    formatCurrency(amount) {
        if (this.env.utils?.formatCurrency) {
            return this.env.utils.formatCurrency(amount);
        }
        return "$" + Number(amount || 0).toFixed(2);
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
        const cap = this.pos.models["tint.base.capacity"]
            .getAll()
            .find(
                (c) =>
                    c.base_type_id?.id === this.props.baseTypeId &&
                    c.size_id?.id === this.props.sizeId
            );
        return cap ? cap.max_points : 0;
    }

    /** Fórmulas compatibles con la base y presentación actuales. */
    get formulasForLine() {
        return this.pos.models["tint.color.formula"]
            .getAll()
            .filter(
                (f) =>
                    f.base_type_id?.id === this.props.baseTypeId &&
                    f.size_id?.id === this.props.sizeId
            );
    }

    /** Colores disponibles para la base y presentación actuales, filtrados por búsqueda. */
    get availableColors() {
        const term = this.state.search.trim().toLowerCase();
        const formulaColors = this.formulasForLine.map((f) => f.color_id).filter((c) => c);
        const colors = [...formulaColors];

        // Incluye el color seleccionado si no está en la lista
        if (this.state.colorId && this.pos.models["tint.color"]) {
            const selected = this.pos.models["tint.color"].get(this.state.colorId);
            if (selected && !colors.some((c) => c.id === selected.id)) {
                colors.push(selected);
            }
        }

        const unique = new Map(colors.map((c) => [c.id, c]));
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
        return this.formulasForLine.find((f) => f.color_id?.id === this.state.colorId) || null;
    }

    get selectedColor() {
        return this.state.colorId
            ? this.pos.models["tint.color"].get(this.state.colorId)
            : null;
    }

    /** Dosis de colorante de la fórmula seleccionada. */
    get doses() {
        return this.selectedFormula
            ? formulaDoses(this.pos, this.selectedFormula)
            : [];
    }

    get tintedPriceDetails() {
        if (!this.selectedFormula || !this.props.baseProduct) {
            return null;
        }
        const order = this.pos.getOrder();
        return computeTintedPriceDetails(
            this.pos,
            this.props.baseProduct,
            this.selectedFormula,
            order?.getPartner(),
            undefined,
            { pricelist: orderPricelist(order), containers: this.props.containers }
        );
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

    /**
     * Renglón del acuerdo de descuento del cliente para la base y el color: «Acuerdo Entintado
     * · 10%», lo que descuenta por envase y el precio neto. Va aparte del precio a cobrar, como el descuento
     * de la línea.
     */
    get agreementDiscountRow() {
        const agreement = this.tintedPriceDetails?.agreement;
        if (agreement?.type !== "discount") {
            return null;
        }
        const amount = (this.finalPrice * Number(agreement.discount || 0)) / 100;
        return {
            label: _t("Acuerdo %(agreement)s", { agreement: agreement.originLabel }),
            amount,
            netPrice: this.finalPrice - amount,
        };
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

    get remainingPoints() {
        return this.capacityPoints - this.totalPoints;
    }

    get capacityPercent() {
        if (!this.capacityPoints || this.capacityPoints <= 0) {
            return 0;
        }
        return (this.totalPoints / this.capacityPoints) * 100;
    }

    get isOverCapacity() {
        return this.capacityPoints > 0 && this.totalPoints > this.capacityPoints;
    }

    get requiresExtraction() {
        return Boolean(this.baseType && this.baseType.requires_extraction);
    }

    /** Litros a extraer según el porcentaje de la base y volumen del envase. */
    get extractionLiters() {
        if (!this.requiresExtraction || !this.size) {
            return 0;
        }
        return (this.size.volume_liters * (this.baseType.extraction_percentage || 0)) / 100;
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
