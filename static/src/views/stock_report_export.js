import { registry } from "@web/core/registry";
import { StockReportListView } from "@stock/views/list/stock_report_list_view";

class StockReportExportController extends StockReportListView.Controller {
    static template = "entintados_pdv.StockReportExportList";

    exportStockReport() {
        this.env.searchModel.trigger("direct-export-data");
    }
}

registry.category("views").add("entintados_stock_report_list", {
    ...StockReportListView,
    Controller: StockReportExportController,
});
