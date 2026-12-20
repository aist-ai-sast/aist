/** Replace the deduplication snapshot, treating every reported value as text. */
export function renderDeduplicationRows(tests, root = document) {
    const tbody = root.querySelector('#tests-progress-body');
    if (!tbody) return;
    const rows = document.createDocumentFragment();
    for (const test of tests || []) {
        const row = document.createElement('tr');
        const titleCell = document.createElement('td');
        const title = document.createElement('span');
        title.className = 'whitespace-nowrap';
        title.textContent = test.test_name || ('Test #' + test.test_id);
        titleCell.append(title);

        const progressCell = document.createElement('td');
        const progress = document.createElement('div');
        progress.className = 'progress';
        progress.style.height = '16px';
        const bar = document.createElement('div');
        const reportedPercent = Number(test.percent);
        const percent = Number.isFinite(reportedPercent) ? Math.max(0, Math.min(100, reportedPercent)) : 0;
        bar.className = 'progress-bar';
        bar.classList.toggle('bg-success', Boolean(test.completed));
        bar.setAttribute('role', 'progressbar');
        bar.setAttribute('aria-valuemin', '0');
        bar.setAttribute('aria-valuemax', '100');
        bar.setAttribute('aria-valuenow', String(percent));
        bar.style.width = percent + '%';
        bar.textContent = percent + '%';
        progress.append(bar);
        progressCell.append(progress);

        const countCell = document.createElement('td');
        countCell.className = 'text-end';
        const badge = document.createElement('span');
        badge.className = 'badge bg-gray-500';
        badge.textContent = `${test.processed || 0} / ${test.total_findings || 0}`;
        countCell.append(badge);
        row.append(titleCell, progressCell, countCell);
        rows.append(row);
    }
    if (!rows.childNodes.length) {
        const row = document.createElement('tr');
        const cell = document.createElement('td');
        cell.colSpan = 3;
        cell.className = 'text-muted';
        cell.textContent = 'No tests attached.';
        row.append(cell);
        rows.append(row);
    }
    tbody.replaceChildren(rows);
}

/** Render the preview rows and their count from the same selected collection. */
export function renderFindingsPreview(findings, limit, root = document) {
    const tblBody = root.querySelector('#aist-preview-table tbody');
    if (!tblBody) return;
    tblBody.replaceChildren();
    for (const f of findings.slice(0, limit)) {
        const tr = document.createElement('tr');
        tr.dataset.findingId = String(f.id);

        const tdSel = document.createElement('td');
        const chk = document.createElement('input');
        chk.type = 'checkbox';
        chk.className = 'aist-row-select';
        chk.checked = true;
        tdSel.appendChild(chk);

        const tdSev = document.createElement('td');
        tdSev.textContent = f.severity || '';
        const tdTitle = document.createElement('td');
        tdTitle.textContent = f.title || f.summary || '';
        const tdCwe = document.createElement('td');
        tdCwe.textContent = Array.isArray(f.cwe) ? f.cwe.join(', ') : (f.cwe || '');
        const tdAnalyzer = document.createElement('td');
        tdAnalyzer.textContent = f.analyzer_display || f.analyzer || '';
        const tdLoc = document.createElement('td');
        tdLoc.textContent = [f.file_path, f.line].filter(Boolean).join(':');
        const tdId = document.createElement('td');
        tdId.textContent = f.id;

        tr.append(tdSel, tdSev, tdTitle, tdCwe, tdAnalyzer, tdLoc, tdId);
        tblBody.appendChild(tr);
    }
    const status = root.querySelector('#aist-preview-status');
    if (status) status.textContent = `Showing ${tblBody.rows.length} of ${findings.length} matching findings.`;
}
