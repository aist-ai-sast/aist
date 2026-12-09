/*
 * A launch config's action dialogs: the JSON editor for one action, and the dialog that adds an action
 * with the fields its action type takes.
 *
 * Sets `AistLaunching.launchConfigActions` with `openEditor(action, projectId, configId)` and
 * `openCreate(projectId, configId)`; a saved action reloads the "launchConfigs" table.
 */
(function () {
    "use strict";

    var L = window.AistLaunching;
    var urls = L.config.urls;
    var ACTION = L.config.enums.actionType;

    function actionUrl(template, projectId, configId) {
        return template
            .replace("{project_id}", String(projectId))
            .replace("{config_id}", String(configId));
    }

    // ---------------------------
    // Action JSON editor
    // ---------------------------
    var editLaunchActionModal = document.getElementById("modal-edit-launch-config-action");
    var editLaunchActionJson = $("#lc-action-edit-json");
    var editLaunchActionError = $("#lc-action-edit-error");
    var editingActionId = null;
    var editingActionConfigId = null;
    var editingActionProjectId = null;

    function openEditor(action, projectId, configId) {
        if (!action) return;
        var payload = {
            trigger_status: action.trigger_status,
            action_type: action.action_type,
            config: action.config || {},
        };
        editLaunchActionJson.val(JSON.stringify(payload, null, 2));
        editLaunchActionError.hide().text("");
        editingActionId = action.id;
        editingActionConfigId = configId;
        editingActionProjectId = projectId;
        editLaunchActionModal.showModal();
    }

    $("#btn-save-launch-config-action-json").on("click", function () {
        if (!editingActionId || !editingActionConfigId || !editingActionProjectId) return;
        var payload = L.readJsonObject(editLaunchActionJson, editLaunchActionError);
        if (!payload) return;
        var url = actionUrl(urls.launchConfigActionDetailTpl, editingActionProjectId, editingActionConfigId)
            .replace("{action_id}", String(editingActionId));
        L.patchJson(url, payload).then(function () {
            editLaunchActionModal.close();
            L.reloadTable("launchConfigs");
            L.showToast("Action updated.", "success");
        }).catch(function (err) {
            editLaunchActionError.text("Update failed: " + err).show();
        });
    });

    // ---------------------------
    // New-action dialog
    // ---------------------------
    var createActionModal = document.getElementById("modalCreateLaunchAction");
    var createActionError = document.getElementById("launchActionError");
    var createActionTrigger = document.getElementById("action-trigger-status");
    var createActionType = document.getElementById("action-type");
    var createActionTitle = document.getElementById("action-title");
    var createActionDescription = document.getElementById("action-description");
    var createActionIncludeAiCsv = document.getElementById("action-include-ai-csv");
    var createActionIncludeCommonSummary = document.getElementById("action-include-common-summary");
    var createActionSlackFields = document.getElementById("action-slack-fields");
    var createActionSlackChannels = document.getElementById("action-slack-channels");
    var createActionEmailFields = document.getElementById("action-email-fields");
    var createActionEmails = document.getElementById("action-emails");
    var createActionLogFields = document.getElementById("action-log-fields");
    var createActionLogLevel = document.getElementById("action-log-level");
    var btnSaveLaunchAction = document.getElementById("btn-save-launch-action");
    var createActionProjectId = null;
    var createActionConfigId = null;

    function normalizeList(raw) {
        if (!raw) return [];
        return String(raw)
            .split(",")
            .map(function (v) { return v.trim(); })
            .filter(function (v) { return !!v; });
    }

    function showCreateActionError(message) {
        if (!createActionError) return;
        createActionError.textContent = message;
        createActionError.style.display = "block";
    }

    function showCreateActionFields(kind) {
        if (createActionSlackFields) createActionSlackFields.style.display = (kind === ACTION.PUSH_TO_SLACK) ? "block" : "none";
        if (createActionEmailFields) createActionEmailFields.style.display = (kind === ACTION.SEND_EMAIL) ? "block" : "none";
        if (createActionLogFields) createActionLogFields.style.display = (kind === ACTION.WRITE_LOG) ? "block" : "none";
    }

    function openCreate(projectId, configId) {
        if (!createActionModal) return;
        createActionProjectId = projectId;
        createActionConfigId = configId;

        if (createActionError) {
            createActionError.style.display = "none";
            createActionError.textContent = "";
        }
        if (createActionTrigger) createActionTrigger.selectedIndex = 0;
        if (createActionType) createActionType.selectedIndex = 0;
        if (createActionTitle) createActionTitle.value = "";
        if (createActionDescription) createActionDescription.value = "";
        if (createActionIncludeAiCsv) createActionIncludeAiCsv.checked = false;
        if (createActionIncludeCommonSummary) createActionIncludeCommonSummary.checked = false;
        if (createActionSlackChannels) createActionSlackChannels.value = "";
        if (createActionEmails) createActionEmails.value = "";
        if (createActionLogLevel) createActionLogLevel.value = "INFO";
        if (createActionType) showCreateActionFields(createActionType.value);

        createActionModal.showModal();
    }

    if (createActionType) {
        createActionType.addEventListener("change", function () {
            showCreateActionFields(createActionType.value);
        });
    }
    if (createActionIncludeAiCsv && createActionIncludeCommonSummary) {
        createActionIncludeAiCsv.addEventListener("change", function () {
            if (createActionIncludeAiCsv.checked) {
                createActionIncludeCommonSummary.checked = false;
            }
        });
        createActionIncludeCommonSummary.addEventListener("change", function () {
            if (createActionIncludeCommonSummary.checked) {
                createActionIncludeAiCsv.checked = false;
            }
        });
    }

    if (btnSaveLaunchAction) {
        btnSaveLaunchAction.addEventListener("click", function () {
            if (!createActionProjectId || !createActionConfigId) return;
            var payload = {
                trigger_status: createActionTrigger ? createActionTrigger.value : "",
                action_type: createActionType ? createActionType.value : "",
                config: {},
            };

            var title = createActionTitle ? createActionTitle.value.trim() : "";
            var description = createActionDescription ? createActionDescription.value.trim() : "";
            var includeAiCsv = createActionIncludeAiCsv ? !!createActionIncludeAiCsv.checked : false;
            var includeCommonSummary = createActionIncludeCommonSummary ? !!createActionIncludeCommonSummary.checked : false;

            if (payload.action_type === ACTION.PUSH_TO_SLACK) {
                payload.config.channels = normalizeList(createActionSlackChannels ? createActionSlackChannels.value : "");
                payload.config.title = title;
                payload.config.description = description;
                payload.config.include_ai_csv = includeAiCsv;
                payload.config.include_common_summary = includeCommonSummary;
            } else if (payload.action_type === ACTION.SEND_EMAIL) {
                payload.config.emails = normalizeList(createActionEmails ? createActionEmails.value : "");
                payload.config.title = title;
                payload.config.description = description;
                payload.config.include_ai_csv = includeAiCsv;
                payload.config.include_common_summary = includeCommonSummary;
            } else if (payload.action_type === ACTION.WRITE_LOG) {
                payload.config.level = createActionLogLevel ? createActionLogLevel.value : "INFO";
                payload.config.description = description;
                payload.config.include_ai_csv = includeAiCsv;
            }

            if (payload.action_type === ACTION.PUSH_TO_SLACK && payload.config.channels.length === 0) {
                showCreateActionError("Slack channels are required.");
                return;
            }
            if (payload.action_type === ACTION.SEND_EMAIL && payload.config.emails.length === 0) {
                showCreateActionError("Emails are required.");
                return;
            }

            fetch(actionUrl(urls.launchConfigActionCreateTpl, createActionProjectId, createActionConfigId), {
                method: "POST",
                credentials: "same-origin",
                headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
                body: JSON.stringify(payload),
            }).then(function (r) {
                return r.json().then(function (data) {
                    if (!r.ok) {
                        var msg = data && (data.detail || data.error) ? (data.detail || data.error) : "Failed to save action.";
                        throw new Error(msg);
                    }
                    return data;
                });
            }).then(function () {
                createActionModal.close();
                L.reloadTable("launchConfigs");
                L.showToast("Action added.", "success");
            }).catch(function (err) {
                showCreateActionError("Save failed: " + err);
            });
        });
    }

    L.launchConfigActions = {openEditor: openEditor, openCreate: openCreate};
})();
