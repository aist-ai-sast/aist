/*
 * The Queue tab: the launch-request table, its row deletion and the clearing of old dispatched requests.
 *
 * Registers itself as the "queue" table on `AistLaunching`.
 */
(function () {
    "use strict";

    var L = window.AistLaunching;
    var urls = L.config.urls;

    // Rows of the page in view, by launch-request id, for the row actions.
    var queueById = {};

    // Badge class per PipelineLaunchRequestState value (aist/models/launching.py); others get the default badge.
    var QUEUE_STATE_BADGE_CLASS = {
        PENDING: "label-warning",
        CLAIMED: "label-info",
        PLANNED: "label-info",
        PUBLISHED: "label-info",
        DISPATCHED: "label-primary",
        SUPERSEDED: "label-default",
        FAILED: "label-danger",
        EXPIRED: "label-default",
        CANCELLED: "label-default"
    };

    function queueStateTooltip(q) {
        var parts = [];
        if (q.not_before) parts.push("Not before: " + L.fmtDate(q.not_before));
        if (q.expires_at) parts.push("Expires: " + L.fmtDate(q.expires_at));
        if (q.dispatched_at) parts.push("Dispatched at: " + L.fmtDate(q.dispatched_at));
        if (q.failure_code) parts.push("Failure: " + q.failure_code);
        return parts.join(" · ");
    }

    function queueStatusBadge(q) {
        var state = q.state || "";
        var cls = QUEUE_STATE_BADGE_CLASS[state] || "label-default";
        var label = q.state_label || "Unknown";
        var tooltip = queueStateTooltip(q);
        var html = '<span class="label ' + cls + '"'
            + (tooltip ? ' title="' + L.escapeHtml(tooltip) + '"' : "")
            + ">" + L.escapeHtml(label) + "</span>";
        if (q.capacity_retry_count) {
            html += ' <span class="label label-default" title="Capacity retry count">'
                + "×" + L.escapeHtml(String(q.capacity_retry_count)) + "</span>";
        }
        return html;
    }

    function queueUrl() {
        return urls.queue + ($("#queue-only-pending").is(":checked") ? "?only_pending=true" : "");
    }

    function queueRow(q) {
        queueById[String(q.id)] = q;
        var pipelineLink = q.pipeline_id
            ? ('<a href="' + urls.pipelineDetailTpl.replace("{pipeline_id}", q.pipeline_id) + '">' + q.pipeline_id + "</a>")
            : "";
        var deleteBtn = '<button class="btn btn-xs btn-danger act-queue-delete" data-id="' + q.id + '"><i class="fa-solid fa-trash" aria-hidden="true"></i> Delete</button>';
        return [
            L.fmtDate(q.created),
            L.escapeHtml(q.project_name || (q.project_id ? String(q.project_id) : "")),
            q.schedule_id || "",
            q.launch_config_id || "",
            L.escapeHtml(q.origin_label || ""),
            L.escapeHtml(q.execution_type_label || ""),
            queueStatusBadge(q),
            pipelineLink,
            L.fmtAge(q.age_seconds),
            deleteBtn
        ];
    }

    // DataTables controls are moved into the filter toolbar in initComplete, once they exist.
    var queueTable = $("#tbl-queue").DataTable({
        serverSide: true,
        deferLoading: 0,
        processing: true,
        paging: true,
        searching: true,
        order: [[0, "desc"]],
        columnDefs: [{targets: aistServerTable.unsortedColumns("#tbl-queue"), orderable: false}],
        ajax: aistServerTable({
            table: "#tbl-queue",
            url: queueUrl,
            orderingParam: L.config.orderingParam,
            row: queueRow
        }),
        initComplete: function () {
            L.moveDataTablesControls(this.api(), $("#queue-filters"));
        }
    });

    function loadQueue() {
        queueTable.draw(false);
    }

    L.registerTable("queue", loadQueue);

    $("#btn-refresh-queue").on("click", loadQueue);
    $("#queue-only-pending").on("change", function () {
        queueTable.draw();
    });

    $("#tbl-queue tbody").on("click", "button.act-queue-delete", function () {
        var queueId = $(this).data("id");
        if (!queueId) return;
        var q = queueById[String(queueId)];
        var label = q ? (q.project_name || ("#" + q.project_id)) : ("#" + queueId);
        if (!confirm("Delete queue item for " + label + "?")) return;

        var url = urls.queueDeleteTpl.replace("{queue_id}", String(queueId));
        fetch(url, {
            method: "DELETE",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
        }).then(function (r) {
            if (!r.ok) return r.text().then(function (t) {
                throw new Error(t || "Delete failed");
            });
        }).then(function () {
            loadQueue();
            L.showToast("Queue item deleted.", "success");
        }).catch(function (err) {
            L.showToast("Delete failed: " + err, "danger");
        });
    });

    $("#btn-clear-dispatched").on("click", function () {
        var days = parseInt($("#clear-days").val() || "14", 10);
        if (!(days >= 1 && days <= 365)) return alert("Days must be between 1 and 365");

        fetch(urls.queueClear, {
            method: "POST",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: JSON.stringify({days: days})
        }).then(function (r) {
            return r.json();
        })
            .then(function (resp) {
                alert("Deleted: " + (resp.deleted || 0));
                loadQueue();
            })
            .catch(function (err) {
                alert("Clear failed: " + err);
            });
    });

    document.getElementById("tab-queue").addEventListener("aist:tab-shown", function () {
        queueTable.columns.adjust().draw(false);
    });
})();
