/*
 * The Launch configs tab: the launch-config table grouped by project, each config's details, and the
 * row actions. Editing a config or an action opens the dialogs of launch-config-forms.js and
 * launch-config-actions.js.
 *
 * Registers itself as the "launchConfigs" table on `AistLaunching`.
 */
(function () {
    "use strict";

    var L = window.AistLaunching;
    var urls = L.config.urls;
    var escapeHtml = L.escapeHtml;

    // Rows of the page in view, by launch-config id, for the row actions and the details.
    var launchConfigsById = {};
    // Group label -> collapsed, and config id -> details open, kept across reads of the table.
    var collapsedLaunchConfigGroups = {};
    var expandedLaunchConfigIds = {};

    function launchConfigsUrl() {
        var params = new URLSearchParams();
        var orgId = $("#filter-lc-org").val();
        var projectId = $("#filter-lc-project").val();
        var isDefault = $("#filter-lc-default").val();
        if (orgId) params.set("organization_id", orgId);
        if (projectId) params.set("project_id", projectId);
        if (isDefault !== "") params.set("is_default", isDefault);
        return urls.launchConfigsDashboard + "?" + params.toString();
    }

    // The group a config is listed under: its project, with the organization and project id.
    function launchConfigGroup(cfg) {
        var label = cfg.project_name || (cfg.project ? String(cfg.project) : "—");
        if (cfg.organization_name) {
            label += " — " + cfg.organization_name;
        }
        if (cfg.project) {
            label += " (#" + cfg.project + ")";
        }
        return label;
    }

    function prettyActionType(v) {
        return String(v || "")
            .toLowerCase()
            .replace(/_/g, " ");
    }

    function formatActionSummary(actions) {
        if (!actions || actions.length === 0) return '<span class="text-muted">None</span>';
        var counts = {};
        actions.forEach(function (a) {
            var k = a.action_type || "unknown";
            counts[k] = (counts[k] || 0) + 1;
        });
        var parts = [];
        Object.keys(counts).forEach(function (k) {
            parts.push(prettyActionType(k) + " ×" + counts[k]);
        });
        return escapeHtml(parts.join(", "));
    }

    function launchConfigRow(cfg) {
        launchConfigsById[String(cfg.id)] = cfg;
        var cfgLabel = cfg.name || ("#" + cfg.id);
        var defLabel = cfg.is_default ? '<span class="label label-success">Default</span>' : "";
        var actionsSummary = formatActionSummary(cfg.actions || []);
        var readinessIssues = cfg.readiness && cfg.readiness.issues ? cfg.readiness.issues : [];
        var readinessReason = readinessIssues.map(function (issue) { return issue.detail || issue.code; }).join("; ");
        var runDisabled = cfg.execution_type === L.config.enums.executionType.DAST && (!cfg.readiness || !cfg.readiness.ready);
        var manage = '' +
            '<div class="flex flex-nowrap items-center gap-1" role="group">' +
            '<button class="btn btn-xs btn-primary whitespace-nowrap act-lc-run" data-project-id="' + cfg.project + '" data-id="' + cfg.id + '" title="' + escapeHtml(readinessReason || "Run now") + '"' + (runDisabled ? ' disabled' : '') + '><i class="fa-solid fa-play" aria-hidden="true"></i> Run now</button>' +
            '<button class="btn btn-xs btn-info whitespace-nowrap act-lc-schedule" data-project-id="' + cfg.project + '" data-id="' + cfg.id + '"><i class="fa-solid fa-clock" aria-hidden="true"></i> Schedule</button>' +
            '<button class="btn btn-xs btn-success whitespace-nowrap act-lc-action-add" data-project-id="' + cfg.project + '" data-config-id="' + cfg.id + '"><i class="fa-solid fa-plus" aria-hidden="true"></i> Add action</button>' +
            '<button class="btn btn-xs btn-secondary whitespace-nowrap act-lc-edit" data-project-id="' + cfg.project + '" data-id="' + cfg.id + '"><i class="fa-solid fa-pen" aria-hidden="true"></i> Edit JSON</button>' +
            '<button class="btn btn-xs btn-danger whitespace-nowrap act-lc-delete" data-project-id="' + cfg.project + '" data-id="' + cfg.id + '"><i class="fa-solid fa-trash" aria-hidden="true"></i> Delete</button>' +
            '</div>';

        return [
            '<span class="details-control" data-id="' + cfg.id + '">+</span>',
            escapeHtml(launchConfigGroup(cfg)),
            escapeHtml(cfgLabel),
            defLabel,
            escapeHtml(L.fmtDate(cfg.updated)),
            actionsSummary,
            escapeHtml(cfg.description || ""),
            manage
        ];
    }

    function formatLaunchConfigDetails(item) {
        var paramsJson = escapeHtml(JSON.stringify(item.params || {}, null, 2));
        var actions = item.actions || [];
        var actionsHtml = "";
        var addActionBtn = '<button class="btn btn-xs btn-success whitespace-nowrap act-lc-action-add" ' +
            'data-project-id="' + item.project + '" data-config-id="' + item.id + '">' +
            'Add action</button>';
        actionsHtml += '<div class="launch-actions-toolbar">' + addActionBtn + "</div>";
        if (!actions.length) {
            actionsHtml += '<div class="text-muted small">No actions</div>';
        } else {
            actionsHtml += '<table class="table table-condensed" style="margin-bottom:0;">';
            actionsHtml += '<thead><tr><th>Trigger</th><th>Type</th><th>Config</th><th>Actions</th></tr></thead><tbody>';
            actions.forEach(function (a) {
                var cfg = escapeHtml(JSON.stringify(a.config || {}, null, 2));
                var actionButtons =
                    '<div class="flex flex-nowrap items-center gap-1" role="group">' +
                    '<button class="btn btn-secondary act-lc-action-edit" ' +
                    'data-project-id="' + item.project + '" data-config-id="' + item.id + '" data-action-id="' +
                    a.id + '">Edit</button>' +
                    '<button class="btn btn-danger act-lc-action-delete" ' +
                    'data-project-id="' + item.project + '" data-config-id="' + item.id + '" data-action-id="' +
                    a.id + '"><i class="fa-solid fa-trash" aria-hidden="true"></i> Delete</button>' +
                    '</div>';
                actionsHtml += "<tr>" +
                    "<td>" + escapeHtml(a.trigger_status || "") + "</td>" +
                    "<td>" + escapeHtml(prettyActionType(a.action_type || "")) + "</td>" +
                    "<td><pre class=\"small\">" + cfg + "</pre></td>" +
                    "<td>" + actionButtons + "</td>" +
                    "</tr>";
            });
            actionsHtml += "</tbody></table>";
        }

        return (
            '<div class="launch-config-details">' +
            '<div class="launch-config-details__col">' +
            '<div class="text-muted small">Params</div>' +
            '<pre class="small">' + paramsJson + "</pre>" +
            "</div>" +
            '<div class="launch-config-details__col">' +
            '<div class="text-muted small">Actions</div>' +
            actionsHtml +
            "</div>" +
            "</div>"
        );
    }

    var launchConfigsTable = $("#tbl-launch-configs").DataTable({
        serverSide: true,
        // Read whenever its tab is shown.
        deferLoading: 0,
        processing: true,
        paging: true,
        searching: true,
        order: [[1, "asc"]],
        columnDefs: [
            {orderable: false, searchable: false, targets: aistServerTable.unsortedColumns("#tbl-launch-configs")}
        ],
        ajax: aistServerTable({
            table: "#tbl-launch-configs",
            url: launchConfigsUrl,
            orderingParam: L.config.orderingParam,
            row: launchConfigRow,
            onLoad: reopenExpandedLaunchConfigs
        }),
        initComplete: function () {
            L.moveDataTablesControls(this.api(), $("#launch-configs-filters"));
        },
        drawCallback: function () {
            renderLaunchConfigGroups(this.api());
        }
    });

    // Group headers over the page's configs, each under launchConfigGroup; a collapsed group hides
    // its configs and closes their details.
    function renderLaunchConfigGroups(api) {
        var last = null;
        $("#tbl-launch-configs tbody tr.group").remove();
        api.rows({page: "current"}).every(function () {
            var $row = $(this.node());
            var cfg = launchConfigsById[String($row.find("span.details-control").data("id"))];
            if (!cfg) return;
            var group = launchConfigGroup(cfg);
            var collapsed = !!collapsedLaunchConfigGroups[group];
            if (group !== last) {
                $row.before(
                    '<tr class="group" data-group="' + escapeHtml(group) + '"><td colspan="8">' +
                    (collapsed ? "+" : "–") + " " + escapeHtml(group) + "</td></tr>"
                );
                last = group;
            }
            $row.toggle(!collapsed);
            if (collapsed && this.child.isShown()) {
                this.child.hide();
                $row.removeClass("shown");
                $row.find("span.details-control").text("+");
                delete expandedLaunchConfigIds[String(cfg.id)];
            }
        });
    }

    // After each page arrives, reopen the configs the operator had open, so a refresh, a sort or a
    // new page keeps their view.
    function reopenExpandedLaunchConfigs() {
        $("#tbl-launch-configs tbody span.details-control").each(function () {
            var $ctrl = $(this);
            var id = $ctrl.data("id");
            if (!expandedLaunchConfigIds[String(id)]) return;
            var item = launchConfigsById[String(id)];
            if (item && collapsedLaunchConfigGroups[launchConfigGroup(item)]) return;
            var $row = $ctrl.closest("tr");
            var row = launchConfigsTable.row($row);
            if (row.child && row.child.isShown()) return;
            row.child(formatLaunchConfigDetails(item || {})).show();
            $row.addClass("shown");
            $ctrl.text("–");
        });
    }

    function loadLaunchConfigs() {
        launchConfigsTable.draw(false);
    }

    L.registerTable("launchConfigs", loadLaunchConfigs);

    $("#btn-refresh-launch-configs").on("click", loadLaunchConfigs);
    $("#filter-lc-org, #filter-lc-project, #filter-lc-default").on("change", function () {
        launchConfigsTable.draw();
    });

    $("#tbl-launch-configs tbody").on("click", "td.details-control, span.details-control", function () {
        var $row = $(this).closest("tr");
        var row = launchConfigsTable.row($row);

        if (row.child.isShown()) {
            row.child.hide();
            $row.removeClass("shown");
            $row.find("span.details-control").text("+");
            var closedId = $row.find("span.details-control").data("id");
            if (closedId != null) delete expandedLaunchConfigIds[String(closedId)];
            return;
        }

        var cfgId = $row.find("span.details-control").data("id");
        if (cfgId != null) expandedLaunchConfigIds[String(cfgId)] = true;
        var item = launchConfigsById[String(cfgId)];
        row.child(formatLaunchConfigDetails(item || {})).show();
        $row.addClass("shown");
        $row.find("span.details-control").text("–");
    });

    $("#tbl-launch-configs tbody").on("click", "tr.group", function () {
        var group = $(this).attr("data-group");
        if (!group) return;
        collapsedLaunchConfigGroups[group] = !collapsedLaunchConfigGroups[group];
        renderLaunchConfigGroups(launchConfigsTable);
    });

    // ---------------------------
    // Row actions: edit, run, schedule, delete, and the config's actions
    // ---------------------------
    $("#tbl-launch-configs tbody").on("click", "button.act-lc-edit", function () {
        var configId = $(this).data("id");
        var projectId = $(this).data("project-id");
        if (!configId || !projectId) return;
        L.launchConfigForms.openEditor(launchConfigsById[String(configId)], projectId);
    });

    $("#tbl-launch-configs tbody").on("click", "button.act-lc-run", function () {
        var configId = $(this).data("id");
        var projectId = $(this).data("project-id");
        var url = urls.launchConfigStartTpl
            .replace("{project_id}", String(projectId))
            .replace("{config_id}", String(configId));
        fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: "{}"
        }).then(function (response) {
            return response.json().then(function (data) { return {ok: response.ok, data: data}; });
        }).then(function (result) {
            if (!result.ok) throw new Error(result.data.detail || JSON.stringify(result.data));
            L.showToast("Launch request #" + result.data.id + " queued.", "success");
            L.reloadTable("queue");
        }).catch(function (error) { L.showToast("Run now failed: " + error, "danger"); });
    });

    $("#tbl-launch-configs tbody").on("click", "button.act-lc-schedule", function () {
        var configId = String($(this).data("id"));
        var projectId = String($(this).data("project-id"));
        L.scheduleForm.openFor(projectId, configId, launchConfigsById[configId]);
    });

    $("#tbl-launch-configs tbody").on("click", "button.act-lc-delete", function () {
        var configId = $(this).data("id");
        var projectId = $(this).data("project-id");
        if (!configId || !projectId) return;
        var cfg = launchConfigsById[String(configId)];
        var label = cfg ? (cfg.name || ("#" + configId)) : ("#" + configId);
        if (!confirm("Delete launch config " + label + "?")) return;

        var url = urls.launchConfigDeleteTpl
            .replace("{project_id}", String(projectId))
            .replace("{config_id}", String(configId));
        fetch(url, {
            method: "DELETE",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
        }).then(function (r) {
            if (!r.ok) return r.text().then(function (t) {
                throw new Error(t || "Delete failed");
            });
        }).then(function () {
            loadLaunchConfigs();
            L.showToast("Launch config deleted.", "success");
        }).catch(function (err) {
            L.showToast("Delete failed: " + err, "danger");
        });
    });

    function findLaunchConfigAction(configId, actionId) {
        var cfg = launchConfigsById[String(configId)];
        if (!cfg || !cfg.actions) return null;
        for (var i = 0; i < cfg.actions.length; i++) {
            if (String(cfg.actions[i].id) === String(actionId)) return cfg.actions[i];
        }
        return null;
    }

    $("#tbl-launch-configs tbody").on("click", "button.act-lc-action-add", function () {
        var configId = $(this).data("config-id");
        var projectId = $(this).data("project-id");
        if (!configId || !projectId) return;
        L.launchConfigActions.openCreate(projectId, configId);
    });

    $("#tbl-launch-configs tbody").on("click", "button.act-lc-action-edit", function () {
        var actionId = $(this).data("action-id");
        var configId = $(this).data("config-id");
        var projectId = $(this).data("project-id");
        if (!actionId || !configId || !projectId) return;
        L.launchConfigActions.openEditor(findLaunchConfigAction(configId, actionId), projectId, configId);
    });

    $("#tbl-launch-configs tbody").on("click", "button.act-lc-action-delete", function () {
        var actionId = $(this).data("action-id");
        var configId = $(this).data("config-id");
        var projectId = $(this).data("project-id");
        if (!actionId || !configId || !projectId) return;
        if (!confirm("Delete this action?")) return;
        var url = urls.launchConfigActionDetailTpl
            .replace("{project_id}", String(projectId))
            .replace("{config_id}", String(configId))
            .replace("{action_id}", String(actionId));
        fetch(url, {
            method: "DELETE",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
        }).then(function (r) {
            if (!r.ok) return r.text().then(function (t) {
                throw new Error(t || "Delete failed");
            });
        }).then(function () {
            loadLaunchConfigs();
            L.showToast("Action deleted.", "success");
        }).catch(function (err) {
            L.showToast("Delete failed: " + err, "danger");
        });
    });

    document.getElementById("tab-launch-configs").addEventListener("aist:tab-shown", function () {
        loadLaunchConfigs();
    });
})();
