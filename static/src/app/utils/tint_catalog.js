import { _t } from "@web/core/l10n/translation";

/**
 * Utilidades del catálogo de entintado compartidas por el panel y los diálogos.
 */

/** Capacidad máxima en puntos del envase para un tipo de base y una presentación. */
export function capacityPoints(pos, baseTypeId, sizeId) {
    const capacity = pos.models["tint.base.capacity"]
        .getAll()
        .find((c) => c.base_type_id?.id === baseTypeId && c.size_id?.id === sizeId);
    return capacity ? capacity.max_points : 0;
}

/** Porcentaje de la capacidad del envase ocupado por la dosis total. */
export function capacityPercent(totalPoints, capacity) {
    return capacity > 0 ? (totalPoints / capacity) * 100 : 0;
}

/** Galerías ordenadas por secuencia y nombre. */
export function sortedGalleries(pos) {
    return [...pos.models["tint.gallery"].getAll()].sort(
        (a, b) =>
            (a.sequence || 0) - (b.sequence || 0) || (a.name || "").localeCompare(b.name || "")
    );
}

/** IDs de los colores con fórmulas en la galería. */
export async function galleryColorIds(pos, galleryId) {
    return (await pos.data.call("tint.color.formula", "get_color_ids_for_gallery", [galleryId])) || [];
}

/**
 * Genera las demás presentaciones compatibles de las fórmulas y carga en caja
 * las fórmulas, dosis y colores que devuelve el servidor.
 */
export async function generateOtherSizes(pos, formulaIds) {
    const result = await pos.data.call("tint.color.formula", "generate_other_sizes_pos", [
        formulaIds,
        pos.config.id,
    ]);
    pos.data.models.connectNewData(result.data);
    return {
        createdCount: result.created_count || 0,
        createdNames: (result.created_sizes || []).join(", "),
        omittedSizes: result.omitted_sizes || [],
    };
}

/** Avisa el resultado de generar presentaciones; `emptyMessage` cuando no había pendientes. */
export function notifyGeneratedSizes(notification, { createdCount, createdNames, omittedSizes }, emptyMessage) {
    if (createdCount > 0 && omittedSizes.length > 0) {
        notification.add(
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
        notification.add(msg, { type: "success" });
    } else if (omittedSizes.length > 0) {
        notification.add(
            _t(
                "No se pudo generar ninguna presentación porque exceden la capacidad máxima del envase: %s.",
                omittedSizes.join(", ")
            ),
            { type: "warning" }
        );
    } else {
        notification.add(emptyMessage, { type: "info" });
    }
}

/** Avisa el error al generar presentaciones con el mensaje del servidor si lo hay. */
export function notifyGenerateError(notification, error) {
    console.error("Error al generar otras presentaciones:", error);
    notification.add(
        error?.data?.message || error?.message || _t("No se pudieron generar las demás presentaciones."),
        { type: "danger" }
    );
}
