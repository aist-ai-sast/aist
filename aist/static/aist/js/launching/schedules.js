/*
 * The Schedules tab: the schedules table, its row actions and the bulk-disable buttons.
 *
 * Registers itself as the "schedules" table on `AistLaunching`.
 */
(function () {
    "use strict";

    var L = window.AistLaunching;
    var urls = L.config.urls;

    // Rows of the page in view, by schedule id, for the row actions.
    var schedulesById = {};

    function statusBadge(enabled, dueNow) {
        if (!enabled) return '<span class="label label-default">Disabled</span>';
        if (dueNow) return '<span class="label label-danger">Due now</span> <span class="label label-success">Enabled</span>';
        return '<span class="label label-success">Enabled</span>';
    }

    function schedulesUrl() {
        var params = new URLSearchParams();
        var orgId = $("#filter-org").val();
        var projectId = $("#filter-project").val();
        var enabled = $("#filter-enabled").val();
        if (orgId) params.set("organization_id", orgId);
        if (projectId) params.set("project_id", projectId);
        if (enabled !== "") params.set("enabled", enabled);
        return urls.schedulesList + "?" + params.toString();
    }

    function scheduleRow(s) {
        schedulesById[String(s.id)] = s;
        // Prefer backend-provided names. If absent, do not render blank.
        var projectName = s.project_name || (s.project_id ? String(s.project_id) : "—");
        var launchConfigLabel = s.launch_config_name || (s.launch_config_id ? ("#" + s.launch_config_id) : "—");
        var dueNow = (typeof s.due_now === "boolean") ? s.due_now : false;

        var dueTickDisplay = s.due_tick_human || L.fmtDate(s.due_tick) || "";
        var nextTickDisplay = s.next_tick_human || L.fmtDate(s.next_tick) || "";

        if (!s.next_tick && !s.next_tick_human && s.enabled) {
            nextTickDisplay = '<span class="text-danger">Invalid cron</span>';
        }

        // One row of controls: a flex box keeps them on a line and aligned,
        // which bare spaces between inline-flex buttons do not.
        var actions = '<div class="flex flex-nowrap items-center gap-1">';
        var toggleIcon = s.enabled ? 'fa-ban' : 'fa-check';
        actions += '<button class="btn btn-xs btn-secondary whitespace-nowrap act-toggle" data-id="' + s.id + '" data-enabled="' + (s.enabled ? "1" : "0") + '"><i class="fa-solid ' + toggleIcon + '" aria-hidden="true"></i> ' + (s.enabled ? 'Disable' : 'Enable') + '</button>';
        actions += '<button class="btn btn-xs btn-info whitespace-nowrap act-run-once" data-id="' + s.id + '"><i class="fa-solid fa-play" aria-hidden="true"></i> Run once</button>';
        actions += '<button class="btn btn-xs btn-danger whitespace-nowrap act-delete" data-id="' + s.id + '"><i class="fa-solid fa-trash" aria-hidden="true"></i> Delete</button>';
        actions += '</div>';

        return [
            L.escapeHtml(projectName),
            L.escapeHtml(launchConfigLabel),
            L.escapeHtml(s.cron_expression || ""),
            statusBadge(!!s.enabled, dueNow),
            dueTickDisplay,
            nextTickDisplay,
            actions
        ];
    }

    // The server orders, filters and pages every table on this page; DataTables only draws the page it gets.
    // DataTables injects the length/search controls asynchronously in some setups, so they are moved into
    // the filter toolbar in initComplete, once they exist.
    var schedulesTable = $("#tbl-schedules").DataTable({
        serverSide: true,
        // The first page is asked for with the rest of the page's first reads.
        deferLoading: 0,
        processing: true,
        paging: true,
        searching: true,
        order: [[5, "asc"]],
        columnDefs: [
            {targets: aistServerTable.unsortedColumns("#tbl-schedules"), orderable: false},
            // Actions holds three controls; without a floor the auto layout gives the
            // column less than they need and every row grows a second line.
            {targets: -1, width: "220px"}
        ],
        ajax: aistServerTable({
            table: "#tbl-schedules",
            url: schedulesUrl,
            orderingParam: L.config.orderingParam,
            row: scheduleRow
        }),
        initComplete: function () {
            L.moveDataTablesControls(this.api(), $("#schedules-filters"));
        }
    });

    function loadSchedules() {
        schedulesTable.draw(false);
    }

    L.registerTable("schedules", loadSchedules);

    $("#btn-refresh-schedules").on("click", loadSchedules);
    // A new filter starts from the first page; a refresh keeps the page in view.
    $("#filter-org, #filter-project, #filter-enabled").on("change", function () {
        schedulesTable.draw();
    });

    $("#tbl-schedules tbody").on("click", "button.act-toggle", function () {
        var scheduleId = $(this).data("id");
        var s = schedulesById[String(scheduleId)];

        if (!s) {
            alert("Failed to toggle schedule: schedule is not loaded. Refresh the table.");
            return;
        }
        if (!s.project_id) {
            alert("Failed to toggle schedule: schedule has no project_id.");
            return;
        }
        if (!s.launch_config_id) {
            alert("Failed to toggle schedule: schedule has no launch_config_id.");
            return;
        }

        var url = L.launchConfigScheduleUrl(s.project_id, s.launch_config_id);

        var payload = {enabled: !Boolean(s.enabled)};

        fetch(url, {
            method: "PATCH",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: JSON.stringify(payload)
        }).then(function (r) {
            if (r.ok) return r.json().catch(function () { return {}; });

            return r.text().then(function (t) {
                var msg = t || ("HTTP " + r.status);
                try {
                    var j = JSON.parse(t);
                    if (j && typeof j.detail === "string") msg = j.detail;
                    else if (j && typeof j === "object") {
                        var k = Object.keys(j)[0];
                        if (k && Array.isArray(j[k]) && j[k].length) msg = j[k][0];
                    }
                } catch (e) { /* ignore */ }
                throw new Error(msg);
            });
        }).then(function () {
            loadSchedules();
        }).catch(function (err) {
            alert("Failed to toggle schedule: " + (err && err.message ? err.message : String(err)));
        });
    });

    $("#tbl-schedules tbody").on("click", "button.act-run-once", function () {
        var scheduleId = $(this).data("id");
        if (!scheduleId) return;

        var url = urls.scheduleRunOnceTpl.replace("{launch_schedule_id}", String(scheduleId));

        fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: JSON.stringify({})
        }).then(function (r) {
            if (!r.ok) return r.text().then(function (t) {
                throw new Error(t || "Run once failed");
            });
            return r.json().catch(function () {
                return {};
            });
        }).then(function () {
            L.reloadTable("queue");
            loadSchedules();
        }).catch(function (err) {
            alert("Run once failed: " + err);
        });
    });

    $("#tbl-schedules tbody").on("click", "button.act-delete", function () {
        var scheduleId = $(this).data("id");
        if (!scheduleId) return;
        var s = schedulesById[String(scheduleId)];
        var label = s ? (s.project_name || ("#" + s.project_id)) : ("#" + scheduleId);
        if (!confirm("Delete schedule for " + label + "?")) return;

        if (!s || !s.project_id || !s.launch_config_id) {
            L.showToast("Delete failed: schedule has no launch configuration.", "danger");
            return;
        }
        var url = L.launchConfigScheduleUrl(s.project_id, s.launch_config_id);
        fetch(url, {
            method: "DELETE",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
        }).then(function (r) {
            if (!r.ok) return r.text().then(function (t) {
                throw new Error(t || "Delete failed");
            });
        }).then(function () {
            loadSchedules();
            L.showToast("Schedule deleted.", "success");
        }).catch(function (err) {
            L.showToast("Delete failed: " + err, "danger");
        });
    });

    $("#btn-bulk-disable-org").on("click", function () {
        var orgId = $("#filter-org").val();
        if (!orgId) return alert("Select organization first");
        fetch(urls.bulkDisable, {
            method: "POST",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: JSON.stringify({organization_id: parseInt(orgId, 10)})
        }).then(function (r) {
            return r.json();
        })
            .then(function () {
                loadSchedules();
            })
            .catch(function (err) {
                alert("Bulk disable failed: " + err);
            });
    });

    $("#btn-bulk-disable-project").on("click", function () {
        var projectId = $("#filter-project").val();
        if (!projectId) return alert("Select project first");
        fetch(urls.bulkDisable, {
            method: "POST",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: JSON.stringify({project_id: parseInt(projectId, 10)})
        }).then(function (r) {
            return r.json();
        })
            .then(function () {
                loadSchedules();
            })
            .catch(function (err) {
                alert("Bulk disable failed: " + err);
            });
    });

    document.getElementById("tab-schedules").addEventListener("aist:tab-shown", function () {
        // A table laid out inside a hidden Bootstrap 3 tab has no widths; re-read the page in view to fix them.
        schedulesTable.columns.adjust().draw(false);
    });
})();
