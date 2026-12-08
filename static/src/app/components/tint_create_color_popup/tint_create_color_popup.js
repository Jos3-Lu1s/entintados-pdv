import { Component, onMounted, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { formatPoints } from "@entintados_pdv/app/utils/tint_points";
import { colorantPointPrice } from "@entintados_pdv/app/utils/tint_order";
import { recordId } from "@entintados_pdv/app/utils/agreement_rules";
import {
    capacityPercent,
    capacityPoints,
    generateOtherSizes,
    sortedGalleries,
} from "@entintados_pdv/app/utils/tint_catalog";

/**
 * Diálogo independiente para registrar un nuevo color (tint.color)
 * y opcionalmente su fórmula inicial (tint.color.formula).
 */
export class TintCreateColorPopup extends Component {
    static template = "entintados_pdv.TintCreateColorPopup";
    static components = { Dialog };
    static props = {
        title: { type: String, optional: true },
        baseTypeId: { optional: true },
        sizeId: { optional: true },
        getPayload: { type: Function, optional: true },
        close: Function,
    };
    static defaultProps = {
        title: _t("Crear Color"),
        baseTypeId: false,
        sizeId: false,
    };

    setup() {
        this.pos = useService("pos");
        this.notification = useService("notification");

        // Galería por defecto: la configurada en caja, luego la de código «ODM» y luego la primera por secuencia.
        const galleries = sortedGalleries(this.pos);
        const resolvedGallery =
            this.pos.models["tint.gallery"].get(recordId(this.pos.config.tint_default_gallery_id)) ||
            galleries.find((g) => (g.code || "").toUpperCase() === "ODM") ||
            galleries[0];
        const initialGalleryId = resolvedGallery ? String(resolvedGallery.id) : "";

        this.state = useState({
            // Datos del color
            newColorName: "",
            newColorNotes: "",
            colorNumberPreview: _t("Consultando consecutivo…"),

            // Galería por defecto, base y presentación para la fórmula
            newGalleryId: initialGalleryId,
            newBaseTypeId: this.props.baseTypeId ? String(this.props.baseTypeId) : "",
            newSizeId: this.props.sizeId ? String(this.props.sizeId) : "",

            // Líneas de fórmula y dosis
            selectedColorantId: "",
            newColorantPoints: 1,
            newFormulaLines: [],

            generateOtherSizes: true,

            isCreatingColor: false,
            createColorError: "",
        });
        onMounted(() => this.loadColorNumberPreview());
    }

    async loadColorNumberPreview() {
        try {
            if (this.defaultGallery) {
                this.state.colorNumberPreview = await this.pos.data.call(
                    "tint.gallery", "get_pos_color_number_preview", [[this.defaultGallery.id]]
                );
                return;
            }
        } catch {
            // The server still assigns the code when the color is saved.
        }
        this.state.colorNumberPreview = _t("Consecutivo no disponible");
    }

    get defaultGallery() {
        const galleryId = parseInt(this.state.newGalleryId);
        if (galleryId && this.pos.models["tint.gallery"]) {
            return this.pos.models["tint.gallery"].get(galleryId) || null;
        }
        return null;
    }

    get baseTypes() {
        if (!this.pos.models["tint.base.type"]) {
            return [];
        }
        return [...this.pos.models["tint.base.type"].getAll()]
            .sort((a, b) => (a.name || "").localeCompare(b.name || ""));
    }

    get sizes() {
        if (!this.pos.models["tint.size"]) {
            return [];
        }
        return [...this.pos.models["tint.size"].getAll()]
            .sort((a, b) => (a.sequence || 0) - (b.sequence || 0));
    }

    get codePrefix() {
        return this.defaultGallery?.code_prefix || "";
    }

    get colorants() {
        if (!this.pos.models["product.product"]) {
            return [];
        }
        return [...this.pos.models["product.product"].getAll()]
            .filter((p) => p.tint_role === "colorant")
            .sort((a, b) => (a.display_name || a.name || "").localeCompare(b.display_name || b.name || ""));
    }

    get newCapacityPoints() {
        const baseTypeId = parseInt(this.state.newBaseTypeId);
        const sizeId = parseInt(this.state.newSizeId);
        return baseTypeId && sizeId ? capacityPoints(this.pos, baseTypeId, sizeId) : 0;
    }

    get capacityPercent() {
        return capacityPercent(this.newFormulaTotalPoints, this.newCapacityPoints);
    }

    get isOverCapacity() {
        return this.newCapacityPoints > 0 && this.newFormulaTotalPoints > this.newCapacityPoints;
    }

    get newFormulaTotalPoints() {
        return this.state.newFormulaLines.reduce((acc, l) => acc + (l.points || 0), 0);
    }

    get newFormulaCostMax() {
        return this.state.newFormulaLines.reduce((acc, l) => {
            const colorant = this.pos.models["product.product"].get(l.colorantId);
            return acc + (l.points || 0) * colorantPointPrice(colorant);
        }, 0);
    }

    formatCurrency(amount) {
        return this.env.utils.formatCurrency(amount);
    }

    formatPoints(total) {
        return formatPoints(total);
    }

    addColorantLine() {
        const colorantId = parseInt(this.state.selectedColorantId);
        const points = parseFloat(this.state.newColorantPoints);
        if (!colorantId || isNaN(colorantId)) {
            return;
        }
        if (!points || points <= 0 || isNaN(points)) {
            return;
        }
        const colorant = this.pos.models["product.product"].get(colorantId);
        if (!colorant) {
            return;
        }

        const existing = this.state.newFormulaLines.find((l) => l.colorantId === colorantId);
        if (existing) {
            existing.points = Number(points.toFixed(4));
            existing.highlighted = true;
            if (existing._highlightTimeout) {
                clearTimeout(existing._highlightTimeout);
            }
            existing._highlightTimeout = setTimeout(() => {
                existing.highlighted = false;
            }, 1000);
        } else {
            this.state.newFormulaLines.push({
                colorantId,
                colorantName: colorant.display_name || colorant.name,
                points: Number(points.toFixed(4)),
                highlighted: false,
            });
        }
        this.state.selectedColorantId = "";
        this.state.newColorantPoints = 1;
    }

    onUpdateColorantPoints(line, event) {
        const rawValue = event.target.value;
        if (rawValue === "" || rawValue === null || rawValue === undefined) {
            line.points = 0;
            return;
        }
        const val = parseFloat(rawValue);
        line.points = !isNaN(val) && val >= 0 ? val : 0;
    }

    removeColorantLine(index) {
        const line = this.state.newFormulaLines[index];
        if (line?._highlightTimeout) {
            clearTimeout(line._highlightTimeout);
        }
        this.state.newFormulaLines.splice(index, 1);
    }

    /** Primer motivo por el que el color todavía no puede guardarse, o cadena vacía. */
    get validationError() {
        if (!this.state.newColorName.trim()) {
            return _t("El nombre del color es obligatorio.");
        }
        if (!parseInt(this.state.newGalleryId)) {
            return _t("No se encontró una galería por defecto válida para el TPV.");
        }
        if (!parseInt(this.state.newBaseTypeId)) {
            return _t("Debes seleccionar un Tipo de Base.");
        }
        if (!parseInt(this.state.newSizeId)) {
            return _t("Debes seleccionar una Presentación.");
        }
        if (!this.state.newFormulaLines.length) {
            return _t("Debes agregar al menos un colorante a la fórmula.");
        }
        const invalidLine = this.state.newFormulaLines.find(
            (l) => !l.points || l.points <= 0 || isNaN(l.points)
        );
        if (invalidLine) {
            return _t(
                "Todos los colorantes deben tener una dosis válida mayor a cero (colorante «%s»).",
                invalidLine.colorantName || invalidLine.colorantId
            );
        }
        if (this.isOverCapacity) {
            return _t(
                "La dosis total de la fórmula (%s) excede la capacidad del envase (%s).",
                this.formatPoints(this.newFormulaTotalPoints),
                this.formatPoints(this.newCapacityPoints)
            );
        }
        return "";
    }

    get canSaveColor() {
        return !this.state.isCreatingColor && !this.validationError;
    }

    /** Avisa el resultado del registro del color y de la generación de presentaciones. */
    notifySaved(colorLabel, generated) {
        if (!generated) {
            this.notification.add(_t("¡Color %s y fórmula registrados exitosamente!", colorLabel), {
                type: "success",
            });
            return;
        }
        const { createdCount, createdNames, omittedSizes } = generated;
        if (createdCount > 0 && omittedSizes.length > 0) {
            this.notification.add(
                _t(
                    "Color %(color)s registrado. Se generaron las presentaciones (%(created)s), pero se omitieron por exceder la capacidad del envase: %(omitted)s.",
                    {
                        color: colorLabel,
                        created: createdNames || createdCount,
                        omitted: omittedSizes.join(", "),
                    }
                ),
                { type: "warning" }
            );
        } else if (createdCount > 0) {
            const msg = createdNames
                ? _t("¡Color %(color)s registrado y presentaciones generadas: %(created)s!", {
                      color: colorLabel,
                      created: createdNames,
                  })
                : _t("¡Color %(color)s y %(count)s presentaciones adicionales generados exitosamente!", {
                      color: colorLabel,
                      count: createdCount,
                  });
            this.notification.add(msg, { type: "success" });
        } else if (omittedSizes.length > 0) {
            this.notification.add(
                _t(
                    "Color %(color)s registrado, pero las demás presentaciones no se generaron porque exceden la capacidad máxima del envase: %(omitted)s.",
                    { color: colorLabel, omitted: omittedSizes.join(", ") }
                ),
                { type: "warning" }
            );
        } else {
            this.notification.add(_t("¡Color %s y fórmula registrados exitosamente!", colorLabel), {
                type: "success",
            });
        }
    }

    async saveNewColor() {
        const validationError = this.validationError;
        if (validationError) {
            this.state.createColorError = validationError;
            return;
        }
        const galleryId = parseInt(this.state.newGalleryId);
        const baseTypeId = parseInt(this.state.newBaseTypeId);
        const sizeId = parseInt(this.state.newSizeId);

        this.state.isCreatingColor = true;
        this.state.createColorError = "";

        try {
            // 1. Crear tint.color
            const vals = {
                name: this.state.newColorName.trim(),
                gallery_id: galleryId,
            };
            if (this.state.newColorNotes.trim()) {
                vals.notes = this.state.newColorNotes.trim();
            }
            const [colorRecord] = await this.pos.data.create("tint.color", [vals]);
            const colorId = colorRecord?.id;
            if (!colorId) {
                throw new Error(_t("No se pudo obtener el identificador del color creado."));
            }

            // 2. Crear fórmula y líneas de dosis
            const [formulaRecord] = await this.pos.data.create("tint.color.formula", [
                { color_id: colorId, base_type_id: baseTypeId, size_id: sizeId },
            ]);
            const formulaId = formulaRecord?.id;
            if (!formulaId) {
                throw new Error(_t("No se pudo obtener el identificador de la fórmula creada."));
            }
            await this.pos.data.create(
                "tint.color.formula.line",
                this.state.newFormulaLines.map((l, idx) => ({
                    formula_id: formulaId,
                    colorant_id: l.colorantId,
                    points: Number(parseFloat(l.points).toFixed(4)),
                    sequence: (idx + 1) * 10,
                }))
            );

            // POS create caches the submitted values. Read the saved formula
            // so the cache also contains its computed gallery and dose links.
            try {
                await this.pos.data.callRelated("tint.color.formula", "get_pos_formulas", [
                    this.pos.config.id, [["id", "=", formulaId]],
                ], {}, false);
            } catch (error) {
                console.warn("No se pudo actualizar la fórmula guardada en caja:", error);
            }

            let generated = null;
            if (this.state.generateOtherSizes) {
                try {
                    generated = await generateOtherSizes(this.pos, [formulaId]);
                } catch (genError) {
                    console.warn("Error al generar presentaciones automáticas:", genError);
                    this.notification.add(
                        genError?.data?.message ||
                            genError?.message ||
                            _t("Fórmula inicial guardada. Puedes generar las demás presentaciones desde el panel de entintado."),
                        { type: "warning" }
                    );
                }
            }

            // Refresca en caja el código asignado por el servidor y los campos calculados con la fórmula.
            try {
                await this.pos.data.read("tint.color", [colorId], [
                    "name",
                    "display_name",
                    "code",
                    "has_formula",
                    "base_type_summary",
                ]);
            } catch (readErr) {
                console.warn("No se pudo refrescar tint.color tras crear la fórmula:", readErr);
                const baseType = this.pos.models["tint.base.type"].get(baseTypeId);
                if (baseType?.name) {
                    Object.assign(colorRecord, { base_type_summary: baseType.name, has_formula: true });
                }
            }
            const color = this.pos.models["tint.color"].get(colorId) || colorRecord;
            const colorLabel = color.code ? `[${color.code}]` : "";
            if (!this.state.generateOtherSizes || generated) {
                this.notifySaved(colorLabel, generated);
            }

            this.props.getPayload?.({
                colorId,
                color,
                formulaId,
                galleryId,
                baseTypeId,
                sizeId,
            });

            this.props.close();
        } catch (error) {
            console.error("Error al crear el color/fórmula:", error);
            this.state.createColorError =
                error?.data?.message ||
                error?.message ||
                _t("No se pudo crear el color/fórmula. Verifica los datos introducidos.");
        } finally {
            this.state.isCreatingColor = false;
        }
    }

    cancel() {
        this.props.close();
    }
}
